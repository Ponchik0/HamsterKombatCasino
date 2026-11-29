from __future__ import annotations

import io
from pathlib import Path
from typing import Iterable

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]


def _hex_to_rgb(color_int: int) -> tuple[int, int, int]:
    val = int(color_int) & 0xFFFFFF
    return ((val >> 16) & 0xFF, (val >> 8) & 0xFF, val & 0xFF)


def _blend(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def _load_font(size: int, *, bold: bool = False):
    if ImageFont is None:
        return None
    candidates = (
        [
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for fpath in candidates:
        if Path(fpath).exists():
            try:
                return ImageFont.truetype(fpath, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _draw_vertical_bg(width: int, height: int, top_rgb: tuple[int, int, int], bot_rgb: tuple[int, int, int]):
    img = Image.new("RGBA", (width, height), (*top_rgb, 255))
    draw = ImageDraw.Draw(img)
    for y in range(height):
        c = _blend(top_rgb, bot_rgb, y / max(1, height - 1))
        draw.line([(0, y), (width, y)], fill=(*c, 255))
    return img


def _paste_circular_avatar(
    canvas,
    avatar_bytes: bytes | None,
    x: int,
    y: int,
    size: int,
    accent: tuple[int, int, int],
    initials: str,
) -> None:
    if avatar_bytes:
        try:
            av = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
            av = ImageOps.fit(av, (size, size), centering=(0.5, 0.5))
            mask = Image.new("L", (size, size), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
            ring = Image.new("RGBA", (size + 4, size + 4), (0, 0, 0, 0))
            ImageDraw.Draw(ring).ellipse((0, 0, size + 3, size + 3), outline=(*accent, 170), width=2)
            canvas.paste(av, (x, y), mask)
            canvas.paste(ring, (x - 2, y - 2), ring)
            return
        except Exception:
            pass

    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(overlay).ellipse(
        (x, y, x + size, y + size),
        fill=(34, 37, 46, 255),
        outline=(255, 255, 255, 36),
        width=1,
    )
    canvas.alpha_composite(overlay)
    f = _load_font(22, bold=True)
    ImageDraw.Draw(canvas).text((x + size / 2, y + size / 2), initials, fill=(224, 228, 236, 255), font=f, anchor="mm")


def render_profile_card(
    *,
    display_name: str,
    title_label: str,
    rank_label: str,
    level: int,
    vip_label: str,
    xp: int,
    xp_progress_ratio: float,
    xp_progress_label: str,
    balance: int,
    bank: int,
    deposit: int,
    net_worth: int,
    gems: int,
    accent_color: int = 0x4E5D94,
    buffs: Iterable[str] = (),
    avatar_bytes: bytes | None = None,
) -> io.BytesIO | None:
    """Render a clean, matte-dark minimalist player profile card."""
    if Image is None or ImageDraw is None:
        return None

    w, h = 840, 276
    accent = _hex_to_rgb(accent_color)
    # Very subtle matte charcoal canvas with restrained theme tint
    bg_top = _blend((24, 26, 32), accent, 0.05)
    bg_bot = (17, 18, 23)
    img = _draw_vertical_bg(w, h, bg_top, bg_bot)

    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)

    # Crisp 1px hairlines and a tiny accent indicator dot
    ld.rounded_rectangle([1, 1, w - 2, h - 2], radius=16, outline=(255, 255, 255, 24), width=1)
    ld.line([(32, 108), (w - 32, 108)], fill=(255, 255, 255, 18), width=1)

    # Restrained VIP pill (matte dark slate, subtle hairline border)
    vip_w = max(96, len(vip_label) * 8 + 26)
    ld.rounded_rectangle([w - 32 - vip_w, 32, w - 32, 58], radius=8, fill=(255, 255, 255, 12), outline=(255, 255, 255, 28), width=1)
    ld.ellipse([w - 32 - vip_w + 11, 41, w - 32 - vip_w + 19, 49], fill=(*accent, 230))

    buff_list = [b for b in buffs if b]
    if buff_list:
        buff_txt = "  •  ".join(buff_list)[:32]
        bw = min(240, len(buff_txt) * 7 + 24)
        ld.rounded_rectangle([w - 32 - bw, 65, w - 32, 87], radius=7, fill=(59, 165, 93, 24), outline=(59, 165, 93, 90), width=1)

    # Subtle matte container on the right for secondary metrics
    px1, py1, px2, py2 = 436, 126, w - 32, 220
    ld.rounded_rectangle([px1, py1, px2, py2], radius=12, fill=(255, 255, 255, 8), outline=(255, 255, 255, 16), width=1)
    mid_x = (px1 + px2) // 2
    ld.line([(mid_x, py1 + 14), (mid_x, py2 - 14)], fill=(255, 255, 255, 14), width=1)
    ld.line([(px1 + 16, 173), (px2 - 16, 173)], fill=(255, 255, 255, 14), width=1)

    # Thin 4px XP progress track along bottom
    bx1, by1, bx2, by2 = 32, 248, w - 32, 254
    ld.rounded_rectangle([bx1, by1, bx2, by2], radius=3, fill=(255, 255, 255, 16))
    ratio = max(0.02, min(1.0, float(xp_progress_ratio)))
    ld.rounded_rectangle([bx1, by1, max(bx1 + 8, int(bx1 + (bx2 - bx1) * ratio)), by2], radius=3, fill=(*accent, 220))

    img = Image.alpha_composite(img, layer)
    initials = (display_name.strip()[:2] or "HK").upper()
    _paste_circular_avatar(img, avatar_bytes, 32, 30, 62, accent, initials)

    draw = ImageDraw.Draw(img)
    f_name = _load_font(24, bold=True)
    f_sub = _load_font(14, bold=False)
    f_tag = _load_font(12, bold=True)
    f_lbl = _load_font(12, bold=False)
    f_hero = _load_font(36, bold=True)
    f_val = _load_font(17, bold=True)

    draw.text((112, 33), display_name[:22], fill=(242, 244, 248, 255), font=f_name)
    sub = "  •  ".join(p for p in (title_label, rank_label, f"Уровень {level}") if p)
    draw.text((112, 66), sub, fill=(148, 155, 168, 255), font=f_sub)

    draw.text((w - 32 - (vip_w - 18) / 2, 45), vip_label, fill=(228, 232, 240, 255), font=f_tag, anchor="mm")
    if buff_list:
        buff_txt = "  •  ".join(buff_list)[:32]
        bw = min(240, len(buff_txt) * 7 + 24)
        draw.text((w - 32 - bw / 2, 76), buff_txt, fill=(138, 214, 166, 255), font=f_lbl, anchor="mm")

    draw.text((34, 130), "На руках", fill=(140, 148, 162, 255), font=f_lbl)
    draw.text((34, 148), f"${int(balance):,}", fill=(246, 248, 252, 255), font=f_hero)
    draw.text((34, 198), f"Капитал ${int(net_worth):,}", fill=(160, 168, 182, 255), font=f_sub)

    cells = [
        (px1 + 18, py1 + 10, "Банк", f"${int(bank):,}"),
        (mid_x + 18, py1 + 10, "Вклад", f"${int(deposit):,}"),
        (px1 + 18, 179, "Гемы", f"{int(gems):,}"),
        (mid_x + 18, 179, "Опыт", f"{int(xp):,}"),
    ]
    for cx, cy, lbl, val in cells:
        draw.text((cx, cy), lbl, fill=(138, 145, 158, 255), font=f_lbl)
        draw.text((cx, cy + 16), val[:14], fill=(236, 240, 246, 255), font=f_val)

    draw.text((bx1, 229), xp_progress_label, fill=(136, 143, 156, 255), font=f_lbl)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    buf.seek(0)
    return buf


def _draw_playing_card(draw, x: int, y: int, card: tuple[str, str], *, hidden: bool = False) -> None:
    cw, ch = 72, 102
    if hidden:
        draw.rounded_rectangle([x, y, x + cw, y + ch], radius=9, fill=(33, 39, 52, 255), outline=(255, 255, 255, 38), width=1)
        draw.rounded_rectangle([x + 6, y + 6, x + cw - 6, y + ch - 6], radius=6, fill=(27, 32, 43, 255), outline=(255, 255, 255, 20), width=1)
        cx, cy = x + cw / 2, y + ch / 2
        draw.polygon([(cx, cy - 8), (cx + 7, cy), (cx, cy + 8), (cx - 7, cy)], outline=(140, 150, 170, 220), fill=(38, 45, 60, 255))
        return

    rank, raw_suit = card
    suit_ascii = {"♠️": "♠", "♥️": "♥", "♦️": "♦", "♣️": "♣"}.get(raw_suit, raw_suit[0] if raw_suit else "♠")
    is_red = suit_ascii in {"♥", "♦"}
    ink = (205, 68, 68, 255) if is_red else (31, 36, 45, 255)

    draw.rounded_rectangle([x, y, x + cw, y + ch], radius=9, fill=(242, 244, 247, 255), outline=(200, 206, 216, 255), width=1)
    f_rank = _load_font(18, bold=True)
    f_suit = _load_font(30, bold=False)
    draw.text((x + 9, y + 7), rank, fill=ink, font=f_rank)
    draw.text((x + cw - 9, y + ch - 7), rank, fill=ink, font=f_rank, anchor="rd")
    draw.text((x + cw / 2, y + ch / 2 + 2), suit_ascii, fill=ink, font=f_suit, anchor="mm")


def render_blackjack_table(
    *,
    player_name: str,
    player_hand: list[tuple[str, str]],
    dealer_hand: list[tuple[str, str]],
    player_score: int,
    dealer_score: int,
    bet: int,
    hide_dealer: bool = True,
    status_banner: str = "Твой ход",
    status_color: int = 0x4E5D94,
) -> io.BytesIO | None:
    """Render a restrained matte felt Blackjack table."""
    if Image is None or ImageDraw is None:
        return None

    w, h = 800, 384
    img = _draw_vertical_bg(w, h, (18, 38, 31), (13, 27, 22))
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)

    od.rounded_rectangle([1, 1, w - 2, h - 2], radius=18, outline=(255, 255, 255, 26), width=1)
    od.line([(32, 54), (w - 32, 54)], fill=(255, 255, 255, 16), width=1)
    od.line([(32, 212), (w - 32, 212)], fill=(255, 255, 255, 16), width=1)

    st_rgb = _hex_to_rgb(status_color)
    od.rounded_rectangle([w - 220, 222, w - 32, 248], radius=8, fill=(*st_rgb, 36), outline=(*st_rgb, 140), width=1)

    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img)

    f_hdr = _load_font(13, bold=True)
    f_lbl = _load_font(15, bold=True)
    f_st = _load_font(13, bold=True)

    draw.text((32, 24), "БЛЭКДЖЕК", fill=(195, 212, 203, 255), font=f_hdr)
    draw.text((w - 32, 24), f"Ставка: ${bet:,}", fill=(224, 232, 227, 255), font=f_hdr, anchor="ra")

    dealer_label = f"Дилер  •  {'?' if hide_dealer else dealer_score}"
    draw.text((32, 68), dealer_label, fill=(180, 200, 190, 255), font=f_lbl)
    for i, card in enumerate(dealer_hand[:7]):
        _draw_playing_card(draw, 32 + i * 86, 94, card, hidden=(hide_dealer and i == 1))

    draw.text((32, 225), f"{player_name[:20]}  •  {player_score}", fill=(238, 244, 240, 255), font=f_lbl)
    draw.text((w - 126, 235), status_banner[:22], fill=(240, 245, 242, 255), font=f_st, anchor="mm")

    for i, card in enumerate(player_hand[:7]):
        _draw_playing_card(draw, 32 + i * 86, 258, card, hidden=False)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    buf.seek(0)
    return buf
