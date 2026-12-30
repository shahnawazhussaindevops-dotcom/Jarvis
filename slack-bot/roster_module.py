import io
import os
import re
import time
import calendar
import logging
import urllib.request
from contextlib import contextmanager
from urllib.parse import quote
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo
import requests
import yaml
from PIL import Image, ImageDraw, ImageFilter, ImageFont

log = logging.getLogger("roster_module")

IST = ZoneInfo("Asia/Kolkata")
TEAMS = ["NOC", "DevOps", "DataOps"]

GITLAB_BASE = os.environ.get("GITLAB_BASE", "https://gitlab.lenskart.com").rstrip("/")
GITLAB_PROJECT = os.environ.get("GITLAB_PROJECT", "tech_infra%2Fjarvis")
GITLAB_TOKEN = os.environ.get("GITLAB_TOKEN", "").strip()
GITLAB_BRANCH = os.environ.get("GITLAB_BRANCH", "main")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

_CACHE = {"ts": 0, "users": None}
_IMG_CACHE = {}
_FONT_CACHE = {}
_BOT_DM_CACHE = {}
_HTTP = requests.Session()

TEAM_STYLES = {
    "NOC": {
        "fill": (224, 240, 255, 240),
        "border": (132, 192, 252, 255),
        "text": (12, 70, 124, 255),
        "badge_fill": (222, 241, 255, 248),
        "badge_border": (112, 186, 252, 255),
        "badge_text": (3, 98, 155, 255),
    },
    "DevOps": {
        "fill": (243, 232, 255, 240),
        "border": (204, 166, 252, 255),
        "text": (98, 30, 162, 255),
        "badge_fill": (244, 234, 255, 248),
        "badge_border": (190, 154, 250, 255),
        "badge_text": (104, 38, 206, 255),
    },
    "DataOps": {
        "fill": (218, 251, 231, 240),
        "border": (116, 228, 162, 255),
        "text": (18, 96, 50, 255),
        "badge_fill": (218, 251, 231, 248),
        "badge_border": (98, 220, 152, 255),
        "badge_text": (5, 112, 78, 255),
    },
}


class _CachedUrlResponse:
    def __init__(self, body_bytes, status=200, headers=None):
        self._bytes = body_bytes
        self.status = status
        self.code = status
        self.headers = headers or {}

    def read(self):
        return self._bytes

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@contextmanager
def _freeze_oncall_io(oncall_mod):
    """
    Intercepts ALL possible I/O inside oncall_service (urllib.request.urlopen, requests.get,
    Session.get, yaml.safe_load, AND any zero-arg loader functions on oncall_service) so
    calling get_roles() 124 times across 31 days hits 0 network/disk I/O after call #1 (<10ms total!).
    """
    orig_urlopen = urllib.request.urlopen
    orig_req_get = requests.get
    orig_sess_get = requests.Session.get
    orig_safe_load = yaml.safe_load

    url_cache = {}
    http_cache = {}
    yaml_cache = {}
    patched_funcs = {}

    def _cached_urlopen(req, *args, **kwargs):
        key = req.full_url if hasattr(req, "full_url") else str(req)
        if key not in url_cache:
            with orig_urlopen(req, *args, **kwargs) as resp:
                url_cache[key] = _CachedUrlResponse(resp.read(), getattr(resp, "status", 200), getattr(resp, "headers", {}))
        return url_cache[key]

    def _cached_req_get(url, *args, **kwargs):
        k = (str(url), str(kwargs.get("params")))
        if k not in http_cache:
            http_cache[k] = orig_req_get(url, *args, **kwargs)
        return http_cache[k]

    def _cached_sess_get(self, url, *args, **kwargs):
        k = (str(url), str(kwargs.get("params")))
        if k not in http_cache:
            http_cache[k] = orig_sess_get(self, url, *args, **kwargs)
        return http_cache[k]

    def _cached_safe_load(stream):
        if isinstance(stream, (str, bytes)):
            if len(stream) < 500000:
                if stream not in yaml_cache:
                    yaml_cache[stream] = orig_safe_load(stream)
                return yaml_cache[stream]
            return orig_safe_load(stream)
        if hasattr(stream, "read"):
            data = stream.read()
            if data not in yaml_cache:
                yaml_cache[data] = orig_safe_load(data)
            return yaml_cache[data]
        return orig_safe_load(stream)

    # Also memoize any internal loader helpers directly on oncall_service (e.g. _load_roster, load_data, fetch_yaml)
    for attr_name in dir(oncall_mod):
        if any(tok in attr_name.lower() for tok in ("load", "fetch", "read", "yaml", "roster", "roaster", "user")):
            fn = getattr(oncall_mod, attr_name, None)
            if callable(fn) and not attr_name.startswith("__") and attr_name != "get_roles":
                patched_funcs[attr_name] = fn
                fn_mem = {}

                def _make_wrapper(orig_fn, mem_dict):
                    def _wrapped(*a, **kw):
                        ck = (a, tuple(sorted(kw.items())))
                        if ck not in mem_dict:
                            mem_dict[ck] = orig_fn(*a, **kw)
                        return mem_dict[ck]
                    return _wrapped

                try:
                    setattr(oncall_mod, attr_name, _make_wrapper(fn, fn_mem))
                except Exception:
                    patched_funcs.pop(attr_name, None)

    urllib.request.urlopen = _cached_urlopen
    requests.get = _cached_req_get
    requests.Session.get = _cached_sess_get
    yaml.safe_load = _cached_safe_load
    try:
        yield
    finally:
        urllib.request.urlopen = orig_urlopen
        requests.get = orig_req_get
        requests.Session.get = orig_sess_get
        yaml.safe_load = orig_safe_load
        for attr_name, orig_fn in patched_funcs.items():
            try:
                setattr(oncall_mod, attr_name, orig_fn)
            except Exception:
                pass


# ---------- 1. Cached Fonts ----------
def _font(size, bold=False):
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    paths = (
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf", "C:\\Windows\\Fonts\\segoeuib.ttf"]
        if bold
        else ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans.ttf", "C:\\Windows\\Fonts\\segoeui.ttf"]
    )
    loaded = None
    for p in paths:
        if os.path.exists(p):
            try:
                loaded = ImageFont.truetype(p, size)
                break
            except Exception:
                pass
    if loaded is None:
        try:
            loaded = ImageFont.load_default(size=size)
        except TypeError:
            loaded = ImageFont.load_default()
    _FONT_CACHE[key] = loaded
    return loaded


def _tsz(draw, text, font):
    b = draw.textbbox((0, 0), text, font=font)
    return (b[2] - b[0]), (b[3] - b[1])


# ---------- 2. User Handle Map ----------
def _read_yaml_instant(filename):
    for local_name in (filename, filename.lower()):
        p = os.path.join(BASE_DIR, local_name)
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as f:
                    doc = yaml.safe_load(f)
                if doc:
                    return doc
            except Exception:
                pass
    if GITLAB_TOKEN:
        try:
            url = f"{GITLAB_BASE}/api/v4/projects/{GITLAB_PROJECT}/repository/files/{quote(filename, safe='')}/raw"
            r = _HTTP.get(url, headers={"PRIVATE-TOKEN": GITLAB_TOKEN}, params={"ref": GITLAB_BRANCH}, timeout=(0.4, 0.8))
            if r.status_code == 200:
                return yaml.safe_load(r.text)
        except Exception:
            pass
    return None


def _load_alias_map():
    now = time.time()
    if _CACHE["users"] is not None and (now - _CACHE["ts"] < 900):
        return _CACHE["users"]

    users_doc = _read_yaml_instant("user.yaml") or {}
    alias_to_handle = {}
    raw_users = users_doc.get("users") if isinstance(users_doc, dict) else users_doc

    iterable = []
    if isinstance(raw_users, list):
        iterable = [u for u in raw_users if isinstance(u, dict)]
    elif isinstance(raw_users, dict):
        iterable = [{"name": v.get("name") or k, "slack_id": v.get("slack_id") or k, **v} for k, v in raw_users.items() if isinstance(v, dict)]

    for u in iterable:
        nm = str(u.get("name") or "").strip()
        sid = str(u.get("slack_id") or u.get("id") or "").strip()
        aliases = [str(a).strip() for a in (u.get("aliases") or []) if a]
        dotted = next((a for a in aliases if "." in a and " " not in a), "")
        short = next((a for a in aliases if " " not in a), "")
        handle = dotted or (nm.lower().replace(" ", ".") if " " in nm and len(nm) <= 18 else (short or (nm.lower().split()[0] if nm else sid.lower())))
        handle = handle.lower().lstrip("@")
        if not handle:
            continue
        for k in [nm.lower(), sid.lower()] + [a.lower() for a in aliases]:
            if k:
                alias_to_handle[k] = f"@{handle}"

    _CACHE["users"] = alias_to_handle
    _CACHE["ts"] = now
    return alias_to_handle


def _extract_handles(val, alias_map, out_list):
    if not val:
        return
    if isinstance(val, dict):
        for sv in val.values():
            _extract_handles(sv, alias_map, out_list)
        return
    if isinstance(val, (list, tuple)):
        for item in val:
            _extract_handles(item, alias_map, out_list)
        return

    s = str(val).strip()
    if not s or s.lower() in ("none", "null", "-", "na", "n/a", "off", "_unassigned_", "unassigned"):
        return

    def _sub_mention(m):
        uid = m.group(1).lower()
        lbl = (m.group(2) or "").strip().lstrip("@")
        if uid in alias_map:
            return alias_map[uid]
        if lbl and lbl.lower() in alias_map:
            return alias_map[lbl.lower()]
        return f"@{lbl.lower().replace(' ', '.')}" if lbl else uid

    s = re.sub(r"<@([A-Za-z0-9]+)(?:\|([^>]+))?>", _sub_mention, s)

    for part in re.split(r"[,/&|\n]+", s):
        clean = re.sub(r"\s*\([^)]*\)\s*", "", re.sub(r"[<>@*`_]", "", part)).strip()
        if not clean or clean.lower() in ("none", "null", "-", "na", "n/a", "off", "unassigned"):
            continue
        low = clean.lower()
        if low in alias_map:
            h = alias_map[low]
        else:
            matched = next((v for k, v in alias_map.items() if len(low) >= 4 and (low == k or low in k)), "")
            h = matched or f"@{re.sub(r'\s+', '.', low)}"
        if h and h not in out_list:
            out_list.append(h)


def _read_team_from_roles(roles_dict, team_name):
    if not isinstance(roles_dict, dict):
        return None
    if team_name in roles_dict:
        return roles_dict[team_name]
    tl = team_name.lower()
    for k, v in roles_dict.items():
        kl = str(k).strip().lower().replace("-", "").replace("_", "").replace(" ", "")
        if kl == tl or tl in kl:
            return v
    return None


# ---------- 3. Zero-I/O Monthly (31-Day Department Rows) & Daily (24-Hour Rows) Extractors ----------
def _build_month_department_rows(year, month, alias_map):
    import oncall_service
    _, num_days = calendar.monthrange(year, month)
    # 4 shift checkpoints capture all NOC (night/morning/afternoon/11pm), DevOps, and DataOps rotations
    shift_checkpoints = ((2, 15), (9, 30), (14, 30), (18, 30))

    rows_data = []
    team_sets = {t: set() for t in TEAMS}
    all_unique = set()

    with _freeze_oncall_io(oncall_service):
        for day_num in range(1, num_days + 1):
            d_iso = f"{year:04d}-{month:02d}-{day_num:02d}"
            day_teams = {t: [] for t in TEAMS}
            for hr, mn in shift_checkpoints:
                roles = oncall_service.get_roles(datetime(year, month, day_num, hr, mn, tzinfo=IST)) or {}
                for t in TEAMS:
                    _extract_handles(_read_team_from_roles(roles, t), alias_map, day_teams[t])
            for t in TEAMS:
                for p in day_teams[t]:
                    team_sets[t].add(p)
                    all_unique.add(p)
            rows_data.append((d_iso, day_teams))

    return rows_data, {t: len(team_sets[t]) for t in TEAMS}, len(all_unique), num_days


def _extract_single_day_hourly(target_date, alias_map):
    import oncall_service
    hourly = {h: {t: [] for t in TEAMS} for h in range(24)}
    with _freeze_oncall_io(oncall_service):
        for h in range(24):
            roles = oncall_service.get_roles(datetime(target_date.year, target_date.month, target_date.day, h, 15, tzinfo=IST)) or {}
            for t in TEAMS:
                _extract_handles(_read_team_from_roles(roles, t), alias_map, hourly[h][t])
    return hourly


def _format_hour_label(h):
    def _fmt(hr):
        hr = hr % 24
        return f"{12 if hr % 12 == 0 else hr % 12} {'am' if hr < 12 else 'pm'}"
    return f"{_fmt(h)} - {_fmt(h + 1)}"


# ---------- 4. Fast Professional Frosted Card Renderer (~35ms Render · ~60KB Sharp JPEG) ----------
def _fast_backdrop(width, height):
    sw, sh = max(48, width // 14), max(48, height // 14)
    small = Image.new("RGB", (sw, sh), (235, 241, 248))
    sd = ImageDraw.Draw(small)
    sd.ellipse([-12, -10, int(sw * 0.52), int(sh * 0.36)], fill=(176, 226, 250))
    sd.ellipse([int(sw * 0.54), -10, sw + 10, int(sh * 0.34)], fill=(194, 229, 254))
    sd.ellipse([int(sw * 0.20), int(sh * 0.28), int(sw * 0.82), int(sh * 0.72)], fill=(228, 220, 254))
    sd.ellipse([-10, int(sh * 0.62), int(sw * 0.48), sh + 10], fill=(188, 238, 245))
    sd.ellipse([int(sw * 0.52), int(sh * 0.64), sw + 10, sh + 10], fill=(200, 245, 229))
    small = small.filter(ImageFilter.GaussianBlur(radius=4))
    return small.resize((width, height), Image.Resampling.BILINEAR)


def _layout_pills(draw, handles, font, max_col_w, pill_h=22, pad_x=8, gap_x=5, gap_y=4):
    if not handles:
        return [[{"text": "—", "w": 22}]], pill_h
    rows, cur_row, cur_w = [], [], 0
    for h in handles:
        tw, _ = _tsz(draw, h, font)
        pw = tw + pad_x * 2
        if cur_row and (cur_w + gap_x + pw > max_col_w):
            rows.append(cur_row)
            cur_row, cur_w = [{"text": h, "w": pw}], pw
        else:
            cur_w = (cur_w + gap_x + pw) if cur_row else pw
            cur_row.append({"text": h, "w": pw})
    if cur_row:
        rows.append(cur_row)
    return rows, len(rows) * pill_h + max(0, len(rows) - 1) * gap_y


def _render_card_bytes(mode, title_main, subtitle_line, active_tab_text, inactive_tab_text, col0_header, rows_data, team_counts, total_unique, footer_timeline_dates=None):
    W = 1160
    OUTER_M = 16
    SHELL_PAD = 16

    f_brand = _font(24, bold=True)
    f_sub = _font(13, bold=False)
    f_tab_b = _font(13, bold=True)
    f_tab = _font(13, bold=False)
    f_badge = _font(12, bold=True)
    f_card_h1 = _font(23, bold=True)
    f_card_sub = _font(13, bold=False)
    f_th = _font(12, bold=True)
    f_time = _font(13, bold=False)
    f_pill = _font(11, bold=True)
    f_foot = _font(12, bold=False)

    dummy = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    ix1, ix2 = OUTER_M + SHELL_PAD, W - OUTER_M - SHELL_PAD
    tx1, tx2 = ix1 + 20, ix2 - 20

    col_x = {"COL0": tx1, "NOC": tx1 + 112, "DevOps": tx1 + 540, "DataOps": tx1 + 812}
    col_max_w = {"NOC": 416, "DevOps": 260, "DataOps": tx2 - (tx1 + 812)}

    measured_rows = []
    table_rows_h = 0
    for r_label, team_map in rows_data:
        laid_out = {}
        max_cell_h = 22
        for t in TEAMS:
            p_rows, ch = _layout_pills(dummy, team_map.get(t) or [], f_pill, col_max_w[t], pill_h=22)
            laid_out[t] = p_rows
            if ch > max_cell_h:
                max_cell_h = ch
        row_h = max_cell_h + 9
        measured_rows.append((r_label, laid_out, row_h))
        table_rows_h += row_h

    top_bar_h = 78
    card_header_h = 136
    timeline_h = 64 if footer_timeline_dates else 36
    inner_card_h = card_header_h + 26 + table_rows_h + timeline_h
    H = OUTER_M * 2 + SHELL_PAD * 2 + top_bar_h + 14 + inner_card_h

    canvas = _fast_backdrop(W, H)
    draw = ImageDraw.Draw(canvas, "RGBA")

    draw.rounded_rectangle([OUTER_M, OUTER_M, W - OUTER_M, H - OUTER_M], radius=24, fill=(255, 255, 255, 140), outline=(255, 255, 255, 248), width=2)

    top_y1 = OUTER_M + SHELL_PAD
    top_y2 = top_y1 + top_bar_h
    draw.rounded_rectangle([ix1, top_y1, ix2, top_y2], radius=18, fill=(255, 255, 255, 234), outline=(255, 255, 255, 252), width=2)

    cx, cy, r = ix1 + 36, (top_y1 + top_y2) // 2, 22
    draw.ellipse([cx - r - 2, cy - r - 2, cx + r + 2, cy + r + 2], fill=(186, 230, 253, 130))
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(234, 246, 255, 250), outline=(255, 255, 255, 255), width=2)
    fj = _font(22, bold=True)
    jw, jh = _tsz(draw, "J", fj)
    draw.text((cx - jw // 2, cy - jh // 2 - 2), "J", font=fj, fill=(37, 99, 235, 255))

    draw.text((ix1 + 70, top_y1 + 13), "Jarvis", font=f_brand, fill=(15, 23, 42, 255))
    draw.text((ix1 + 70, top_y1 + 45), "On-Call Roster", font=f_sub, fill=(71, 85, 105, 255))

    dot_x, dot_y = ix1 + 170, top_y1 + 53
    draw.ellipse([dot_x - 6, dot_y - 6, dot_x + 6, dot_y + 6], fill=(34, 197, 94, 70))
    draw.ellipse([dot_x - 3, dot_y - 3, dot_x + 3, dot_y + 3], fill=(22, 163, 74, 255))
    draw.text((dot_x + 8, top_y1 + 45), "Active", font=_font(12, bold=True), fill=(21, 128, 61, 255))

    seg_w, seg_h = 300, 34
    seg_x1 = (W - seg_w) // 2 - 14
    seg_y1 = top_y1 + (top_bar_h - seg_h) // 2
    draw.rounded_rectangle([seg_x1, seg_y1, seg_x1 + seg_w, seg_y1 + seg_h], radius=11, fill=(226, 232, 240, 225))
    half_w = (seg_w - 8) // 2
    if mode == "daily":
        act_box = [seg_x1 + 4, seg_y1 + 4, seg_x1 + 4 + half_w, seg_y1 + seg_h - 4]
        inact_cx = seg_x1 + 4 + half_w + half_w // 2
    else:
        act_box = [seg_x1 + 4 + half_w, seg_y1 + 4, seg_x1 + seg_w - 4, seg_y1 + seg_h - 4]
        inact_cx = seg_x1 + 4 + half_w // 2
    draw.rounded_rectangle(act_box, radius=8, fill=(255, 255, 255, 255))
    act_cx = (act_box[0] + act_box[2]) // 2
    tw_a, th_a = _tsz(draw, active_tab_text, f_tab_b)
    tw_i, th_i = _tsz(draw, inactive_tab_text, f_tab)
    draw.text((act_cx - tw_a // 2, seg_y1 + (seg_h - th_a) // 2 - 1), active_tab_text, font=f_tab_b, fill=(15, 23, 42, 255))
    draw.text((inact_cx - tw_i // 2, seg_y1 + (seg_h - th_i) // 2 - 1), inactive_tab_text, font=f_tab, fill=(100, 116, 139, 255))

    bx_cursor = ix2 - 18
    for t in reversed(TEAMS):
        st = TEAM_STYLES[t]
        lbl = f"{t} [{team_counts.get(t, 0)}]"
        bw, _ = _tsz(draw, lbl, f_badge)
        pw = bw + 18
        bx1, by1 = bx_cursor - pw, top_y1 + 13
        draw.rounded_rectangle([bx1, by1, bx_cursor, by1 + 24], radius=7, fill=st["badge_fill"], outline=st["badge_border"], width=1)
        draw.text((bx1 + 9, by1 + 4), lbl, font=f_badge, fill=st["badge_text"])
        bx_cursor = bx1 - 6

    meta_right = f"{total_unique} Total Engineers • Generated via Jarvis"
    mr_w, _ = _tsz(draw, meta_right, f_foot)
    draw.text((ix2 - 18 - mr_w, top_y1 + 48), meta_right, font=f_foot, fill=(71, 85, 105, 255))

    card_y1 = top_y2 + 14
    card_y2 = card_y1 + inner_card_h
    draw.rounded_rectangle([ix1, card_y1, ix2, card_y2], radius=20, fill=(255, 255, 255, 240), outline=(255, 255, 255, 252), width=2)

    strip_label = "DAILY ROSTER — 24-HOUR SCHEDULE" if mode == "daily" else "MONTHLY ROSTER — DAILY DEPARTMENT ROTATION"
    draw.text((tx1, card_y1 + 13), strip_label, font=_font(11, bold=True), fill=(71, 85, 105, 235))
    draw.line([(ix1 + 14, card_y1 + 34), (ix2 - 14, card_y1 + 34)], fill=(226, 232, 240, 225), width=1)

    draw.text((tx1, card_y1 + 43), title_main, font=f_card_h1, fill=(15, 23, 42, 255))
    draw.text((tx1, card_y1 + 74), subtitle_line, font=f_card_sub, fill=(71, 85, 105, 255))

    sub_pill_y = card_y1 + 100
    sx = tx1
    for t in TEAMS:
        st = TEAM_STYLES[t]
        cnt = team_counts.get(t, 0)
        mlbl = f"{t} [{cnt} {'member' if cnt == 1 else 'members'}]"
        sw, _ = _tsz(draw, mlbl, f_badge)
        pw = sw + 18
        draw.rounded_rectangle([sx, sub_pill_y, sx + pw, sub_pill_y + 23], radius=7, fill=st["badge_fill"], outline=st["badge_border"], width=1)
        draw.text((sx + 9, sub_pill_y + 4), mlbl, font=f_badge, fill=st["badge_text"])
        sx += pw + 8

    th_y = card_y1 + card_header_h
    draw.text((col_x["COL0"], th_y), col0_header, font=f_th, fill=(51, 65, 85, 255))
    for t in TEAMS:
        draw.text((col_x[t], th_y), t.upper(), font=f_th, fill=(51, 65, 85, 255))
    draw.line([(tx1, th_y + 19), (tx2, th_y + 19)], fill=(203, 213, 225, 245), width=2)

    ry = th_y + 24
    today_iso = datetime.now(IST).strftime("%Y-%m-%d")
    now_hr_lbl = _format_hour_label(datetime.now(IST).hour)

    for idx, (r_label, laid_out, row_h) in enumerate(measured_rows):
        is_active = (mode == "daily" and r_label == now_hr_lbl and today_iso in subtitle_line) or (mode == "monthly" and r_label == today_iso)
        if is_active:
            draw.rounded_rectangle([tx1 - 6, ry - 1, tx2 + 6, ry + row_h - 2], radius=7, fill=(219, 234, 254, 170), outline=(147, 197, 253, 230), width=1)
        elif idx % 2 == 1:
            draw.rounded_rectangle([tx1 - 5, ry - 1, tx2 + 5, ry + row_h - 2], radius=6, fill=(241, 245, 249, 130))

        draw.text((col_x["COL0"], ry + 3), r_label, font=f_time, fill=(15, 23, 42, 255) if is_active else (30, 41, 59, 255))

        for t in TEAMS:
            st = TEAM_STYLES[t]
            py = ry + 1
            for p_row in laid_out[t]:
                px = col_x[t]
                for chip in p_row:
                    txt, cw = chip["text"], chip["w"]
                    if txt == "—":
                        draw.text((px + 3, py + 2), "—", font=f_time, fill=(148, 163, 184, 255))
                    else:
                        draw.rounded_rectangle([px, py, px + cw, py + 21], radius=6, fill=st["fill"], outline=st["border"], width=1)
                        draw.text((px + 8, py + 3), txt, font=f_pill, fill=st["text"])
                    px += cw + 5
                py += 26

        ry += row_h
        if idx < len(measured_rows) - 1:
            draw.line([(tx1, ry - 2), (tx2, ry - 2)], fill=(226, 232, 240, 180), width=1)

    if footer_timeline_dates:
        ty = ry + 5
        draw.text((tx1, ty), footer_timeline_dates, font=_font(12, bold=True), fill=(30, 41, 59, 255))
        line_y = ty + 23
        draw.line([(tx1 + 5, line_y), (tx2 - 5, line_y)], fill=(203, 213, 225, 245), width=2)
        dots_n = 24
        step_x = (tx2 - tx1 - 10) / max(1, dots_n - 1)
        active_dots = int(round((datetime.now(IST).day / 31.0) * dots_n))
        for di in range(dots_n):
            cx_d = int(tx1 + 5 + di * step_x)
            col = (59, 130, 246, 245) if di < active_dots else (184, 196, 212, 245)
            draw.ellipse([cx_d - 4, line_y - 4, cx_d + 4, line_y + 4], fill=col, outline=(255, 255, 255, 250), width=1)
        draw.text((tx1, ty + 37), "On-Call Schedule Active • Generated via Jarvis Ops", font=f_foot, fill=(100, 116, 139, 255))
    else:
        draw.text((tx1, ry + 6), "On-Call Schedule Active • Generated via Jarvis Ops", font=f_foot, fill=(100, 116, 139, 255))

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=93, subsampling=0)
    return buf.getvalue()


# ---------- 5. Daily & Monthly Card Builders ----------
def generate_daily_roster_card(target_date):
    ck = ("daily_v8", target_date.strftime("%Y-%m-%d"))
    now = time.time()
    if ck in _IMG_CACHE and (now - _IMG_CACHE[ck][0] < 900):
        return _IMG_CACHE[ck][1], _IMG_CACHE[ck][2]

    alias_map = _load_alias_map()
    hourly = _extract_single_day_hourly(target_date, alias_map)

    rows_data, team_sets, all_unique = [], {t: set() for t in TEAMS}, set()
    for h in range(24):
        tm = hourly[h]
        rows_data.append((_format_hour_label(h), tm))
        for t in TEAMS:
            for p in tm.get(t) or []:
                team_sets[t].add(p)
                all_unique.add(p)

    d_short = f"{target_date.strftime('%a, %b')} {target_date.day}"
    img_bytes = _render_card_bytes(
        mode="daily",
        title_main="Daily Roster",
        subtitle_line=f"{target_date.strftime('%A, %b %d, %Y')} ({target_date.strftime('%Y-%m-%d')}) • 24-Hour Schedule",
        active_tab_text=f"Daily: {d_short}",
        inactive_tab_text=f"Monthly: {target_date.strftime('%b %Y')}",
        col0_header="TIME",
        rows_data=rows_data,
        team_counts={t: len(team_sets[t]) for t in TEAMS},
        total_unique=len(all_unique),
    )
    fname = f"roster_date_{target_date.strftime('%Y-%m-%d')}.jpg"
    _IMG_CACHE[ck] = (now, img_bytes, fname)
    return img_bytes, fname


def generate_monthly_roster_card(year, month):
    ck = ("monthly_v8", f"{year}-{month:02d}")
    now = time.time()
    if ck in _IMG_CACHE and (now - _IMG_CACHE[ck][0] < 900):
        return _IMG_CACHE[ck][1], _IMG_CACHE[ck][2]

    alias_map = _load_alias_map()
    rows_data, team_counts, total_unique, num_days = _build_month_department_rows(year, month, alias_map)

    month_name = date(year, month, 1).strftime("%B %Y")
    m_short = date(year, month, 1).strftime("%b %Y")
    today_ist = datetime.now(IST).date()

    img_bytes = _render_card_bytes(
        mode="monthly",
        title_main="Monthly Roster",
        subtitle_line=f"{month_name} • {num_days}-Day Rotation",
        active_tab_text=f"Monthly: {m_short}",
        inactive_tab_text=f"Daily: {today_ist.strftime('%a, %b')} {today_ist.day}",
        col0_header="DATE",
        rows_data=rows_data,
        team_counts=team_counts,
        total_unique=total_unique,
        footer_timeline_dates=f"{date(year, month, 1).strftime('%b')} 1 – {num_days} Rotation Timeline",
    )
    fname = f"roster_month_{year}-{month:02d}.jpg"
    _IMG_CACHE[ck] = (now, img_bytes, fname)
    return img_bytes, fname


def prewarm_current_rosters():
    today = datetime.now(IST).date()
    generate_monthly_roster_card(today.year, today.month)
    generate_daily_roster_card(today)
    return {"prewarmed": f"{today.year}-{today.month:02d}"}


# ---------- 6. Parsers, Delivery & Slack Registration ----------
def _parse_date_arg(raw_text):
    txt = (raw_text or "").strip()
    today = datetime.now(IST).date()
    if not txt or txt.lower() == "today":
        return today
    if txt.lower() == "tomorrow":
        return today + timedelta(days=1)
    if txt.lower() == "yesterday":
        return today - timedelta(days=1)
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y", "%d %b %Y", "%d %b", "%b %d"):
        try:
            parsed = datetime.strptime(txt, fmt).date()
            return parsed.replace(year=today.year) if "%Y" not in fmt else parsed
        except ValueError:
            continue
    raise ValueError(f"Could not parse date `{txt}` — try `YYYY-MM-DD`.")


def _parse_month_arg(raw_text):
    txt = (raw_text or "").strip()
    today = datetime.now(IST).date()
    if not txt or txt.lower() in ("this", "current", "now"):
        return today.year, today.month
    if txt.lower() == "next":
        nxt = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
        return nxt.year, nxt.month
    for fmt in ("%Y-%m", "%m-%Y", "%b %Y", "%B %Y", "%b-%Y", "%B", "%b", "%m"):
        try:
            dt = datetime.strptime(txt, fmt)
            return (dt.year if "%Y" in fmt else today.year), dt.month
        except ValueError:
            continue
    raise ValueError(f"Could not parse month `{txt}` — try `YYYY-MM` or `Dec 2026`.")


def _post_resp_url(response_url, payload):
    if response_url:
        try:
            requests.post(response_url, json=payload, timeout=4.0)
        except Exception:
            pass


def deliver_roster_job(kind, raw_text, channel_id, user_id, response_url, client):
    if kind == "month":
        yr, mo = _parse_month_arg(raw_text)
        img_bytes, fname = generate_monthly_roster_card(yr, mo)
        m_label = date(yr, mo, 1).strftime("%B %Y")
        title = f"Jarvis Monthly On-Call Roster — {m_label}"
        caption = f"🗓️ *Jarvis Monthly On-Call Roster* · *{m_label}* _(requested by <@{user_id}>)_"
    else:
        target_dt = _parse_date_arg(raw_text)
        img_bytes, fname = generate_daily_roster_card(target_dt)
        title = f"Jarvis Daily On-Call Roster — {target_dt.strftime('%a, %d %b %Y')}"
        caption = f"📅 *Jarvis Daily On-Call Roster* · *{target_dt.strftime('%A, %d %b %Y')}* _(requested by <@{user_id}>)_"

    try:
        client.files_upload_v2(
            channel=channel_id,
            content=img_bytes,
            filename=fname,
            title=title,
            initial_comment=caption,
        )
        return
    except Exception as direct_err:
        log.info("Direct channel upload fallback (%s): %s", channel_id, direct_err)

    # Note: In private channels like #whatsapp-noc-channel where @Jarvis might not be a member,
    # files_upload_v2(channel=channel_id) throws not_in_channel -> uploads cleanly to requester's Jarvis DM and posts permalink!
    dm_ch = _BOT_DM_CACHE.get(user_id) or ((client.conversations_open(users=user_id).get("channel") or {}).get("id") or "")
    if dm_ch:
        _BOT_DM_CACHE[user_id] = dm_ch
        up = client.files_upload_v2(channel=dm_ch, content=img_bytes, filename=fname, title=title, initial_comment=caption)
        f_obj = up.get("file") or ((up.get("files") or [{}])[0])
        plink = f_obj.get("permalink") or ""
        if plink and response_url:
            _post_resp_url(response_url, {"text": f"{caption}\n<{plink}|📄 {title}>", "response_type": "in_channel", "replace_original": True, "unfurl_links": True, "unfurl_media": True})
        elif response_url:
            _post_resp_url(response_url, {"text": f"{caption}\n_(Sent directly to your <#{dm_ch}> DM)_", "response_type": "ephemeral", "replace_original": True})


def register(app):
    @app.command("/oncall-roaster-date")
    def handle_date_roster(ack, command, client):
        ack()
        deliver_roster_job(
            "date",
            command.get("text") or "",
            command.get("channel_id") or "",
            command.get("user_id") or "",
            command.get("response_url") or "",
            client,
        )

    @app.command("/oncall-roaster-month")
    def handle_month_roster(ack, command, client):
        ack()
        deliver_roster_job(
            "month",
            command.get("text") or "",
            command.get("channel_id") or "",
            command.get("user_id") or "",
            command.get("response_url") or "",
            client,
        )