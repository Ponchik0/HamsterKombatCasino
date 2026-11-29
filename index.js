"use strict";

const http = require("http");
const https = require("https");
const fs = require("fs");
const path = require("path");
const { spawn, spawnSync } = require("child_process");

const ROOT_DIR = __dirname;
const PY_DEPS_DIR = path.join(ROOT_DIR, ".pydeps");
const GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py";
const startedAt = Date.now();

function loadEnv() {
  const envPath = path.join(ROOT_DIR, ".env");
  if (!fs.existsSync(envPath)) return;
  for (const rawLine of fs.readFileSync(envPath, "utf8").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) continue;
    const eq = line.indexOf("=");
    if (eq <= 0) continue;
    const key = line.slice(0, eq).trim();
    let val = line.slice(eq + 1).trim();
    if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
      val = val.slice(1, -1);
    }
    if (!(key in process.env)) process.env[key] = val;
  }
}

loadEnv();

const PORT = Number(process.env.PORT || process.env.SERVER_PORT || 3000);
const HOST = process.env.WEB_HOST || "0.0.0.0";

const state = {
  status: "starting",
  pythonBin: null,
  pid: null,
  restarts: 0,
  lastError: null,
  child: null,
  stopping: false,
};

function collectSitePackages(baseDir) {
  const paths = [];
  if (!fs.existsSync(baseDir)) return paths;

  const unixLib = path.join(baseDir, "lib");
  if (fs.existsSync(unixLib)) {
    for (const entry of fs.readdirSync(unixLib, { withFileTypes: true })) {
      if (entry.isDirectory() && entry.name.startsWith("python")) {
        const sp = path.join(unixLib, entry.name, "site-packages");
        if (fs.existsSync(sp)) paths.push(sp);
      }
    }
  }

  for (const entry of fs.readdirSync(baseDir, { withFileTypes: true })) {
    if (entry.isDirectory() && entry.name.startsWith("Python")) {
      const sp = path.join(baseDir, entry.name, "site-packages");
      if (fs.existsSync(sp)) paths.push(sp);
    }
  }

  const winLib = path.join(baseDir, "Lib", "site-packages");
  if (fs.existsSync(winLib)) paths.push(winLib);
  return paths;
}

function buildPythonEnv() {
  const env = { ...process.env };
  delete env.PYTHONNOUSERSITE;
  env.PYTHONUSERBASE = PY_DEPS_DIR;
  env.PIP_DISABLE_PIP_VERSION_CHECK = "1";

  const extraSite = collectSitePackages(PY_DEPS_DIR);
  const existingPyPath = (env.PYTHONPATH || "").split(path.delimiter).filter(Boolean);
  const mergedPyPath = [...new Set([...extraSite, ...existingPyPath])];
  if (mergedPyPath.length > 0) {
    env.PYTHONPATH = mergedPyPath.join(path.delimiter);
  }

  const binDir = path.join(PY_DEPS_DIR, process.platform === "win32" ? "Scripts" : "bin");
  env.PATH = [binDir, env.PATH || ""].filter(Boolean).join(path.delimiter);
  return env;
}

function findPython() {
  const candidates = [
    process.env.PYTHON_BIN,
    path.join(ROOT_DIR, ".venv", "bin", "python"),
    path.join(ROOT_DIR, "venv", "bin", "python"),
    path.join(ROOT_DIR, ".venv", "Scripts", "python.exe"),
    path.join(ROOT_DIR, "venv", "Scripts", "python.exe"),
    "/usr/bin/python3",
    "/usr/local/bin/python3",
    "python3",
    "python",
  ].filter(Boolean);

  for (const bin of candidates) {
    try {
      const res = spawnSync(bin, ["--version"], { encoding: "utf8", timeout: 4000 });
      if (res.status === 0) {
        return { bin, version: (res.stdout || res.stderr || "").trim() };
      }
    } catch {
      // probe next binary
    }
  }
  return null;
}

function isVirtualEnv(pythonBin) {
  const res = spawnSync(pythonBin, ["-c", "import sys; raise SystemExit(0 if sys.prefix != sys.base_prefix else 1)"], {
    cwd: ROOT_DIR,
    timeout: 4000,
  });
  return res.status === 0;
}

function hasAllDependencies(pythonBin) {
  const res = spawnSync(pythonBin, ["-c", "import discord, dotenv, PIL, aiohttp, supabase"], {
    cwd: ROOT_DIR,
    env: buildPythonEnv(),
    timeout: 10000,
  });
  return res.status === 0;
}

function hasPip(pythonBin) {
  const res = spawnSync(pythonBin, ["-m", "pip", "--version"], {
    cwd: ROOT_DIR,
    env: buildPythonEnv(),
    stdio: "ignore",
    timeout: 6000,
  });
  return res.status === 0;
}

function runCommandAsync(bin, args, env, timeoutMs = 180000) {
  return new Promise((resolve) => {
    const proc = spawn(bin, args, {
      cwd: ROOT_DIR,
      env,
      stdio: ["ignore", "pipe", "pipe"],
    });
    let stderrText = "";
    const timer = setTimeout(() => {
      try {
        proc.kill("SIGTERM");
      } catch {
        // ignore kill errors
      }
    }, timeoutMs);

    proc.stdout.on("data", (d) => process.stdout.write(d));
    proc.stderr.on("data", (d) => {
      stderrText += d.toString("utf8");
      process.stderr.write(d);
    });
    proc.on("error", (err) => {
      clearTimeout(timer);
      resolve({ status: 1, stderr: String(err) });
    });
    proc.on("exit", (code) => {
      clearTimeout(timer);
      resolve({ status: code ?? 1, stderr: stderrText });
    });
  });
}

function downloadFile(url, destPath, redirects = 0) {
  return new Promise((resolve, reject) => {
    if (redirects > 5) {
      reject(new Error("Too many redirects while downloading get-pip.py"));
      return;
    }
    const req = https.get(url, { timeout: 20000 }, (res) => {
      if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) {
        res.resume();
        const nextUrl = new URL(res.headers.location, url).toString();
        downloadFile(nextUrl, destPath, redirects + 1).then(resolve, reject);
        return;
      }
      if (res.statusCode !== 200) {
        res.resume();
        reject(new Error(`HTTP ${res.statusCode} while downloading ${url}`));
        return;
      }
      const out = fs.createWriteStream(destPath);
      res.pipe(out);
      out.on("finish", () => out.close(() => resolve()));
      out.on("error", (err) => {
        fs.unlink(destPath, () => reject(err));
      });
    });
    req.on("timeout", () => req.destroy(new Error("Download timeout")));
    req.on("error", reject);
  });
}

async function runWithUserFlagFallback(pythonBin, scriptArgs, inVenv) {
  const env = buildPythonEnv();
  if (inVenv) {
    return runCommandAsync(pythonBin, scriptArgs, env);
  }
  const withBreak = await runCommandAsync(pythonBin, [...scriptArgs, "--user", "--break-system-packages"], env);
  if (withBreak.status === 0) return withBreak;
  if (withBreak.stderr.includes("no such option: --break-system-packages")) {
    return runCommandAsync(pythonBin, [...scriptArgs, "--user"], env);
  }
  return withBreak;
}

async function ensurePipAndInstall(pythonBin) {
  fs.mkdirSync(PY_DEPS_DIR, { recursive: true });
  const inVenv = isVirtualEnv(pythonBin);

  if (!hasPip(pythonBin)) {
    console.log("[BOOT] Модуль pip не найден — пробуем ensurepip...");
    const ensureRes = await runCommandAsync(
      pythonBin,
      inVenv ? ["-m", "ensurepip", "--default-pip"] : ["-m", "ensurepip", "--user", "--default-pip"],
      buildPythonEnv(),
      60000
    );
    if (ensureRes.status !== 0 && !hasPip(pythonBin)) {
      console.log("[BOOT] Загружаем get-pip.py для локальной установки в .pydeps...");
      const getPipPath = path.join(PY_DEPS_DIR, "get-pip.py");
      try {
        await downloadFile(GET_PIP_URL, getPipPath);
        const gpRes = await runWithUserFlagFallback(pythonBin, [getPipPath, "--no-warn-script-location"], inVenv);
        if (gpRes.status !== 0 && !hasPip(pythonBin)) {
          return { ok: false, reason: "Не удалось установить pip через get-pip.py." };
        }
      } catch (err) {
        return { ok: false, reason: `Не удалось скачать get-pip.py: ${err.message}` };
      } finally {
        fs.rmSync(getPipPath, { force: true });
      }
    }
  }

  console.log("[BOOT] Установка Python-зависимостей из requirements.txt...");
  const installRes = await runWithUserFlagFallback(
    pythonBin,
    ["-m", "pip", "install", "--no-cache-dir", "--prefer-binary", "--no-warn-script-location", "-r", "requirements.txt"],
    inVenv
  );
  if (installRes.status !== 0) {
    return { ok: false, reason: "Ошибка установки зависимостей из requirements.txt." };
  }
  return { ok: true };
}

async function startBot() {
  const found = findPython();
  if (!found) {
    state.status = "python_missing";
    state.lastError = "Python 3 не найден. Переключите Egg на Python 3.11+ (main.py) или используйте Dockerfile.";
    console.error("[ERROR]", state.lastError);
    return;
  }

  const { bin: pythonBin, version: pythonVer } = found;
  state.pythonBin = pythonBin;
  console.log(`[BOOT] Python: ${pythonBin} (${pythonVer})`);

  if (!hasAllDependencies(pythonBin)) {
    state.status = "installing_deps";
    const prep = await ensurePipAndInstall(pythonBin);
    if (!prep.ok || !hasAllDependencies(pythonBin)) {
      state.status = "deps_error";
      state.lastError = prep.reason || "Зависимости Python не найдены после установки. Рекомендуется переключить Egg на Python 3.11+.";
      console.error("[ERROR]", state.lastError);
      return;
    }
  }

  if (!process.env.DISCORD_BOT_TOKEN || !process.env.SUPABASE_URL || !process.env.SUPABASE_KEY) {
    state.status = "env_missing";
    state.lastError = "Не заданы DISCORD_BOT_TOKEN, SUPABASE_URL или SUPABASE_KEY.";
    console.error("[ERROR]", state.lastError);
    return;
  }

  const runChild = () => {
    if (state.stopping) return;
    state.status = "running";
    const child = spawn(pythonBin, ["-u", "main.py"], {
      cwd: ROOT_DIR,
      env: buildPythonEnv(),
      stdio: ["ignore", "pipe", "pipe"],
    });
    state.child = child;
    state.pid = child.pid;

    child.stdout.on("data", (d) => process.stdout.write(d));
    child.stderr.on("data", (d) => process.stderr.write(d));
    child.on("exit", (code) => {
      state.pid = null;
      if (state.stopping) {
        state.status = "stopped";
        return;
      }
      state.restarts += 1;
      if (state.restarts <= 5) {
        state.status = "restarting";
        setTimeout(runChild, state.restarts * 3000);
      } else {
        state.status = "crashed";
        state.lastError = `Процесс завершился с кодом ${code}`;
      }
    });
  };

  runChild();
}

function createServer() {
  return http.createServer((req, res) => {
    if (req.url === "/" || req.url === "/health" || req.url === "/api/status") {
      res.writeHead(200, { "Content-Type": "application/json; charset=utf-8" });
      res.end(
        JSON.stringify({
          ok: state.status === "running" || state.status === "starting" || state.status === "installing_deps",
          botStatus: state.status,
          pythonBin: state.pythonBin,
          pid: state.pid,
          restarts: state.restarts,
          uptimeSeconds: Math.floor((Date.now() - startedAt) / 1000),
          error: state.lastError,
        })
      );
      return;
    }
    res.writeHead(404, { "Content-Type": "application/json; charset=utf-8" });
    res.end(JSON.stringify({ error: "Not found" }));
  });
}

if (require.main === module) {
  const server = createServer();
  server.listen(PORT, HOST, () => {
    console.log(`[BOOT] Health endpoint: http://${HOST}:${PORT}/health`);
  });

  if (process.env.DISABLE_PYTHON_SPAWN !== "1") {
    startBot().catch((err) => {
      state.status = "crashed";
      state.lastError = String(err);
      console.error("[ERROR]", err);
    });
  }

  const stop = () => {
    state.stopping = true;
    server.close();
    if (state.child && !state.child.killed) state.child.kill("SIGTERM");
    process.exit(0);
  };
  process.on("SIGINT", stop);
  process.on("SIGTERM", stop);
}

module.exports = { buildPythonEnv, collectSitePackages, createServer, findPython };
