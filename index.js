"use strict";

const http = require("http");
const fs = require("fs");
const path = require("path");
const { spawn, spawnSync } = require("child_process");

const ROOT_DIR = __dirname;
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
      if (res.status === 0) return bin;
    } catch {
      // probe next binary
    }
  }
  return null;
}

function startBot() {
  const pythonBin = findPython();
  if (!pythonBin) {
    state.status = "python_missing";
    state.lastError = "Python 3 не найден. Переключите Egg на Python 3.11+ (main.py) или используйте Dockerfile.";
    console.error("[ERROR]", state.lastError);
    return;
  }
  state.pythonBin = pythonBin;

  const dep = spawnSync(pythonBin, ["-c", "import discord, dotenv"], { cwd: ROOT_DIR, timeout: 8000 });
  if (dep.status !== 0) {
    console.log("[BOOT] Установка Python-зависимостей...");
    const pip = spawnSync(pythonBin, ["-m", "pip", "install", "--no-cache-dir", "-r", "requirements.txt"], {
      cwd: ROOT_DIR,
      stdio: "inherit",
      timeout: 180000,
    });
    if (pip.status !== 0) {
      state.status = "deps_error";
      state.lastError = "Ошибка установки зависимостей из requirements.txt.";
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
      env: process.env,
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
          ok: state.status === "running" || state.status === "starting",
          botStatus: state.status,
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
    startBot();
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

module.exports = { createServer, findPython };
