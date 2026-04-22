# pf_helper.py
# ─────────────────────────────────────────────────────────────
# PlayerFantasy.ag browser helper
# Same pattern as BetWar helper.py:
#   - undetected_chromedriver login
#   - JS fetch() for page requests
#   - HTML parsing → normalized schema
# ─────────────────────────────────────────────────────────────

import json
import os
import platform
import re
import subprocess
import time
import warnings

import requests
import undetected_chromedriver as uc
from bs4 import BeautifulSoup
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

warnings.filterwarnings("ignore", category=ResourceWarning)

# ═══════════════════════════════════════════════════════════════
#  CONFIG
# ═══════════════════════════════════════════════════════════════

PF_BASE_URL = "https://engine.playersfantasy.ag"
PF_LOGIN_URL = f"{PF_BASE_URL}/"
PF_SPORTS_URL = f"{PF_BASE_URL}/wager/CreateSports.aspx"

PF_USERNAME = "Gx810"
PF_PASSWORD = "aweedz"

MODE = os.getenv("BET_MODE", "DEV").upper()
print(f"🔧 PF MODE: {MODE}")

TELEGRAM_BOT_TOKEN = os.getenv(
    "TELEGRAM_BOT_TOKEN",
    "8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M",
)

if MODE == "PROD":
    TELEGRAM_CHAT_ID = "-5109728383"
    print("🔴 PF RUNNING IN PRODUCTION MODE")
else:
    TELEGRAM_CHAT_ID = "-5109728383"
    print("🟡 PF RUNNING IN DEVELOPMENT MODE")


# ═══════════════════════════════════════════════════════════════
#  LEAGUE CONFIGS  (league_id → section_continue_button_index)
#  Only the leagues you requested
# ═══════════════════════════════════════════════════════════════

# {friendly_name: (league_id, continue_button_section)}
# Section index = which "Continue" button group the league belongs to
PF_SPORT_LEAGUES = {
    # BASEBALL section (idx 3)
    "MLB":           ("5",     3),
    "MLB_1H":        ("765",   3),
    "MLB_ALT_RL":    ("20663", 3),
    "MLB_ALT_TOT":   ("25469", 3),
    # BASEBALL PROPS section (idx 4)
    "MLB_K":         ("20662", 4),
    "MLB_BASES":     ("20695", 4),
    "MLB_OUTS":      ("21191", 4),
    # BASKETBALL section (idx 6)
    "NBA":           ("3",     6),
    "NBA_1H":        ("122",   6),
    "NBA_ALT":       ("25037", 6),
    "NCAABM":        ("4",     6),
    # HOCKEY section (idx 9)
    "NHL":           ("7",     9),
    # ULTIMATE FIGHTING section (idx 13)
    "MMA":           ("70",    13),
}

# ── Grouped by section for batch fetching (one page load per section) ──
# {continue_button_index: [(league_key, league_id), ...]}
PF_SECTION_GROUPS = {}
for _key, (_lid, _idx) in PF_SPORT_LEAGUES.items():
    PF_SECTION_GROUPS.setdefault(_idx, []).append((_key, _lid))


# ═══════════════════════════════════════════════════════════════
#  TELEGRAM
# ═══════════════════════════════════════════════════════════════

def send_telegram_message(message):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"}
    try:
        resp = requests.post(url, json=payload, timeout=5)
        if resp.status_code == 200:
            print("✅ PF Telegram notification sent")
            return True
        print(f"⚠️ PF Telegram error: {resp.status_code}")
        return False
    except Exception as e:
        print(f"⚠️ PF Telegram failed: {e}")
        return False


# ═══════════════════════════════════════════════════════════════
#  CHROME SETUP  (same as BetWar helper.py)
# ═══════════════════════════════════════════════════════════════

def get_chrome_major_version():
    system = platform.system()
    if system == "Windows":
        try:
            cmd = r'reg query "HKEY_CURRENT_USER\Software\Google\Chrome\BLBeacon" /v version'
            output = subprocess.check_output(cmd, shell=True, stderr=subprocess.DEVNULL)
            version = output.decode().strip().split()[-1]
            major = int(version.split(".")[0])
            print(f"[PF] Detected Chrome version: {version}")
            return major
        except Exception:
            raise RuntimeError("Chrome not found on Windows")
    elif system == "Linux":
        try:
            output = subprocess.check_output(
                ["google-chrome", "--version"], stderr=subprocess.DEVNULL
            ).decode()
            version = re.search(r"(\d+)\.", output).group(1)
            print(f"[PF] Detected Chrome version: {output.strip()}")
            return int(version)
        except Exception:
            raise RuntimeError("Google Chrome not found on Linux")
    else:
        raise RuntimeError(f"Unsupported OS: {system}")


def make_pf_options(headless=True):
    opts = uc.ChromeOptions()
    user_agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
    opts.add_argument(f"--user-agent={user_agent}")
    opts.add_argument("--lang=en-US,en")
    opts.add_argument("--start-maximized")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_argument("--disable-infobars")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-background-timer-throttling")
    opts.add_argument("--disable-backgrounding-occluded-windows")
    opts.add_argument("--disable-renderer-backgrounding")
    if headless:
        opts.add_argument("--headless=new")
    prefs = {
        "download.prompt_for_download": False,
        "safebrowsing.enabled": True,
        "profile.managed_default_content_settings.images": 2,
    }
    opts.add_experimental_option("prefs", prefs)
    opts.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    return opts


def kill_zombie_chromes():
    try:
        result = subprocess.run(["pkill", "-f", "chrome"], capture_output=True)
        if result.returncode == 0:
            print("[PF] 🔪 Killed leftover Chrome processes")
        time.sleep(1)
    except Exception as e:
        print(f"[PF] ⚠️ pkill chrome failed: {e}")


# ═══════════════════════════════════════════════════════════════
#  BROWSER LOGIN — driver stays alive forever
# ═══════════════════════════════════════════════════════════════

def create_pf_driver(headless=True, max_retries=10, notify_login=True):
    """
    Creates a Chrome driver, logs into PlayerFantasy, returns the LIVE driver.
    Same pattern as BetWar's create_logged_in_driver().
    """
    kill_zombie_chromes()
    chrome_version = get_chrome_major_version()

    for attempt in range(1, max_retries + 1):
        driver = None
        try:
            print(f"[PF] 🔄 Login attempt {attempt}/{max_retries}...")
            options = make_pf_options(headless=headless)
            driver = uc.Chrome(options=options, version_main=chrome_version)
            wait = WebDriverWait(driver, 45)

            print("[PF] 🌐 Opening login page...")
            driver.get(PF_LOGIN_URL)

            print("[PF] ⏳ Waiting for Cloudflare challenge...")
            time.sleep(1)

            print("[PF] 🔑 Entering credentials...")
            username_field = wait.until(EC.presence_of_element_located(
                (By.ID, "ctl00_MainContent_ctlLogin__UserName")
            ))
            username_field.clear()
            username_field.send_keys(PF_USERNAME)

            password_field = wait.until(EC.presence_of_element_located(
                (By.ID, "ctl00_MainContent_ctlLogin__Password")
            ))
            password_field.clear()
            password_field.send_keys(PF_PASSWORD)

            login_btn = wait.until(EC.element_to_be_clickable(
                (By.ID, "ctl00_MainContent_ctlLogin_BtnSubmit")
            ))
            login_btn.click()

            print("[PF] ⏳ Waiting for login redirect...")
            time.sleep(0.5)

            page_source = driver.page_source
            if "lnkLogout" in page_source or "LogOut.aspx" in page_source:
                print(f"[PF] ✅ Login successful! Driver kept alive.")
                if notify_login:
                    send_telegram_message("✅ <b>Login SUCCESS (PF)</b>\nBrowser session is live.")
                return driver
            elif "Welcome" in driver.current_url or "wager" in driver.current_url:
                print(f"[PF] ✅ Login successful (URL: {driver.current_url})")
                if notify_login:
                    send_telegram_message("✅ <b>Login SUCCESS (PF)</b>\nBrowser session is live.")
                return driver
            else:
                if "ctlLogin" in page_source:
                    raise Exception("Still on login page — credentials may be wrong")
                print("[PF] ℹ️ Proceeding anyway...")
                if notify_login:
                    send_telegram_message("✅ <b>Login SUCCESS (PF)</b>\nBrowser session is live.")
                return driver

        except Exception as e:
            print(f"[PF] ❌ Login attempt {attempt} failed: {str(e)[:150]}")

            if attempt >= 3:
                print("[PF] 💀 3 consecutive login failures — force killing process for Docker restart...")
                import sys
                sys.stdout.flush()
                sys.stderr.flush()
                os._exit(1)

            if driver:
                try:
                    driver.quit()
                except Exception:
                    pass

            if attempt < max_retries:
                wait_time = attempt * 10
                print(f"[PF] ⏳ Waiting {wait_time}s before retry...")
                time.sleep(wait_time)
            else:
                raise RuntimeError(f"[PF] Failed to login after {max_retries} attempts")


# ═══════════════════════════════════════════════════════════════
#  FETCH LEAGUES — JS fetch() inside the live browser
#  Batch: one page load, then one POST per section
#  (multiple league checkboxes per section in a single POST)
# ═══════════════════════════════════════════════════════════════

_cached_sports_html = None
_cached_sports_soup = None
_cached_aspnet_fields = None


def load_sports_page(driver):
    """
    Navigate to CreateSports.aspx ONCE per iteration.
    Caches page source, parsed soup, and ASP.NET fields.
    """
    global _cached_sports_html, _cached_sports_soup, _cached_aspnet_fields

    print("[PF] 📡 Loading sports page...")
    driver.get(f"{PF_SPORTS_URL}?WT=0")
    time.sleep(1.5)

    _cached_sports_html = driver.page_source
    _cached_sports_soup = BeautifulSoup(_cached_sports_html, "html.parser")

    # Detect session expiry: if we landed on the login page instead of sports page
    if "ctlLogin" in _cached_sports_html and "BtnSubmit" in _cached_sports_html:
        raise RuntimeError("AUTH_EXPIRED: sports page redirected to login")

    # Sanity check: if no league checkboxes at all, session is likely dead
    all_checkboxes = _cached_sports_soup.find_all("input", {"name": re.compile(r"^lg_")})
    if not all_checkboxes:
        raise RuntimeError("AUTH_EXPIRED: no league checkboxes on sports page — session likely expired")

    _cached_aspnet_fields = {}
    for name in ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION"):
        el = _cached_sports_soup.find("input", {"name": name})
        _cached_aspnet_fields[name] = el["value"] if el else ""


def clear_sports_cache():
    """Clear cached sports page (call at start of each iteration)."""
    global _cached_sports_html, _cached_sports_soup, _cached_aspnet_fields
    _cached_sports_html = None
    _cached_sports_soup = None
    _cached_aspnet_fields = None


def league_exists_on_page(league_id):
    """Check if a league checkbox exists on the cached sports page (BeautifulSoup)."""
    if _cached_sports_soup is None:
        return False
    cb = _cached_sports_soup.find("input", {"name": f"lg_{league_id}"})
    return cb is not None


def fetch_section_html(driver, league_ids, continue_idx):
    """
    POST a form selecting multiple league checkboxes in one section.
    Uses the cached ASP.NET fields (from load_sports_page).

    Args:
        driver: live Selenium driver
        league_ids: list of league IDs to check (all in same section)
        continue_idx: the Continue button index for this section

    Returns: (html_body, duration_seconds)
    """
    if _cached_aspnet_fields is None:
        raise RuntimeError("AUTH_EXPIRED: sports page not loaded")

    continue_name = f"ctl00$WagerContent$btn_Continue_{continue_idx}"

    # Build form data with all league checkboxes
    form_data = {
        "__EVENTTARGET": "",
        "__EVENTARGUMENT": "",
        "__VIEWSTATE": _cached_aspnet_fields.get("__VIEWSTATE", ""),
        "__VIEWSTATEGENERATOR": _cached_aspnet_fields.get("__VIEWSTATEGENERATOR", ""),
        "__EVENTVALIDATION": _cached_aspnet_fields.get("__EVENTVALIDATION", ""),
        continue_name: "Continue",
    }

    # Add each league checkbox
    for lid in league_ids:
        form_data[f"lg_{lid}"] = lid

    form_data_js = json.dumps(form_data)

    script = f"""
    return await (async () => {{
        try {{
            const formData = {form_data_js};
            const params = new URLSearchParams();
            for (const [key, value] of Object.entries(formData)) {{
                params.append(key, value);
            }}
            const response = await fetch("{PF_SPORTS_URL}?WT=0", {{
                method: "POST",
                headers: {{"Content-Type": "application/x-www-form-urlencoded"}},
                body: params.toString()
            }});
            const status = response.status;
            const text = await response.text();
            return JSON.stringify({{"status": status, "body": text}});
        }} catch (error) {{
            return JSON.stringify({{"status": 0, "error": error.toString()}});
        }}
    }})();
    """

    lid_str = ",".join(league_ids)
    print(f"[PF] 📡 Fetching section {continue_idx} (leagues: {lid_str})...")
    start = time.time()
    result_json = driver.execute_script(script)
    duration = time.time() - start
    result = json.loads(result_json)

    status = result.get("status", 0)
    body = result.get("body", "")
    error = result.get("error", "")

    if error:
        raise RuntimeError(f"AUTH_EXPIRED: JS fetch error: {error}")

    if status in (401, 403):
        raise RuntimeError("AUTH_EXPIRED")

    if status == 500:
        raise RuntimeError("SERVER_500")

    if status == 0:
        raise RuntimeError("AUTH_EXPIRED")

    # Check if session expired (redirected to login form)
    if "ctlLogin" in body and "BtnSubmit" in body:
        raise RuntimeError("AUTH_EXPIRED")

    print(f"[PF] ✅ Section {continue_idx} fetched in {duration:.2f}s")
    return body, duration


# ═══════════════════════════════════════════════════════════════
#  HTML → GAME LIST PARSER
# ═══════════════════════════════════════════════════════════════

def parse_schedule_html(html):
    """
    Parse a SplitSchedule.aspx response into a list of game dicts.
    Each game has: game_id, date, time, visitor{}, home{}
    """
    soup = BeautifulSoup(html, "html.parser")
    games = []

    schedule_divs = soup.find_all("div", class_=re.compile(r"ScheduleGame(Even|Over)"))

    for game_div in schedule_divs:
        rows = game_div.find_all("div", class_="row", recursive=False)
        if len(rows) < 2:
            continue

        visitor = _parse_team_row(rows[0], is_visitor=True)
        home = _parse_team_row(rows[1], is_visitor=False)

        if not visitor or not home:
            continue

        game_id = visitor.get("_game_id") or home.get("_game_id")
        if not game_id:
            continue

        games.append({
            "game_id": game_id,
            "date": visitor.get("date", ""),
            "time": home.get("time", ""),
            "visitor": visitor,
            "home": home,
        })

    return games


def _parse_team_row(row, is_visitor=True):
    """Parse a single team row from the schedule HTML."""
    data = {}

    # Date or Time
    date_col = row.find("div", class_="col-2")
    if date_col:
        text = date_col.get_text(strip=True)
        if is_visitor:
            data["date"] = text
        else:
            data["time"] = text

    # Team name + rotation + pitcher
    team_col = row.find("div", class_="col-4")
    if team_col:
        team_text = team_col.get_text(strip=True)
        rot_match = re.match(r"(\d{2,5})\s+(.+?)(?:\s*$)", team_text)
        if rot_match:
            data["rotation"] = int(rot_match.group(1))
            rest = rot_match.group(2)
        else:
            rest = team_text

        pitcher_span = team_col.find("span", class_=re.compile(r"float-end"))
        if pitcher_span:
            data["pitcher"] = pitcher_span.get_text(strip=True)
            if data["pitcher"] in rest:
                rest = rest.replace(data["pitcher"], "").strip()

        data["name"] = rest.strip()

    # Betting lines (checkboxes)
    bet_cols = row.find_all("div", class_="col-2")
    bet_cols_with_cb = [c for c in bet_cols if c.find("input", {"type": "checkbox"})]

    for col in bet_cols_with_cb:
        cb = col.find("input", {"type": "checkbox"})
        if not cb:
            continue
        value = cb.get("value", "")
        parts = value.split("_")
        if len(parts) != 4:
            continue

        bet_code = int(parts[0])
        data["_game_id"] = parts[1]

        try:
            odds_val = int(parts[3])
        except ValueError:
            odds_val = parts[3]
        try:
            base_val = float(parts[2])
        except ValueError:
            base_val = parts[2]

        # 0=visitor spread, 1=home spread, 2=over, 3=under, 4=visitor ML, 5=home ML
        if bet_code in (4, 5):
            data["moneyline"] = {"odds": odds_val, "value": value}
        elif bet_code == 2:
            data["total"] = {"line": abs(base_val), "odds": odds_val, "side": "over", "value": value}
        elif bet_code == 3:
            data["total"] = {"line": abs(base_val), "odds": odds_val, "side": "under", "value": value}
        elif bet_code in (0, 1):
            data["spread"] = {"line": base_val, "odds": odds_val, "value": value}

    return data


# ═══════════════════════════════════════════════════════════════
#  BUILD SCHEMA  (mirrors BetWar's build_schema)
# ═══════════════════════════════════════════════════════════════

def build_pf_schema(game, sport_name, match_id):
    """
    Convert a parsed PF game into the normalized schema
    that matches BetWar's build_schema output for the 4casters API.
    """
    v = game["visitor"]
    h = game["home"]

    def safe_int(val):
        try:
            val = int(val)
            return val if val != 0 else ""
        except (ValueError, TypeError):
            return ""

    return {
        "gameDate": f"{game.get('date', '')} {game.get('time', '')}".strip(),
        "Sport": sport_name,
        "Match id": match_id,
        "offline": False,

        "Rotation": v.get("rotation", ""),
        "HRotation": h.get("rotation", ""),

        "VTeamName": v.get("name", ""),
        "HTeamName": h.get("name", ""),

        "VPitcher": v.get("pitcher", ""),
        "HPitcher": h.get("pitcher", ""),

        # Run Lines (spreads)
        "VSpread": v.get("spread", {}).get("line", ""),
        "VSpreadOdds": safe_int(v.get("spread", {}).get("odds", "")),

        "HSpread": h.get("spread", {}).get("line", ""),
        "HSpreadOdds": safe_int(h.get("spread", {}).get("odds", "")),

        # Moneylines
        "VMoneyline": safe_int(v.get("moneyline", {}).get("odds", "")),

        "HMoneyline": safe_int(h.get("moneyline", {}).get("odds", "")),

        # Totals
        "Total": v.get("total", {}).get("line", "") if v.get("total") else (
            h.get("total", {}).get("line", "") if h.get("total") else ""
        ),
        "OverOdds": safe_int(v.get("total", {}).get("odds", "")),

        "UnderOdds": safe_int(h.get("total", {}).get("odds", "")),

        "DrawMoney": "",

        # Limits
        "SpreadLimit": 500,
        "MoneyLineLimit": 500,
        "TotalLimit": 500,
    }