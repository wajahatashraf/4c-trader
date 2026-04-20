# scraper.py
# ─────────────────────────────────────────────────────────────
# PlayerFantasy.ag scraper using undetected_chromedriver
# Same browser-based approach as BetWar (browser.py)
# Logs in via Selenium, fetches schedules via JS fetch(),
# parses HTML → clean JSON
# ─────────────────────────────────────────────────────────────

import json
import os
import platform
import re
import subprocess
import sys
import time
import warnings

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


# ═══════════════════════════════════════════════════════════════
#  LEAGUE IDS
# ═══════════════════════════════════════════════════════════════

PF_LEAGUE_IDS = {
    # Live Betting
    "MLB_LIVE": "767",
    # Baseball
    "MLB": "5",
    "MLB_SERIES": "772",
    "MLB_1H": "765",
    "MLB_TEAM_TOTALS": "1665",
    "MLB_1H_TEAM_TOTALS": "20863",
    "MLB_ALT_RUNLINES": "20663",
    "MLB_ALT_TOTALS": "25469",
    "COLLEGE_BASEBALL": "6",
    # Baseball Props
    "MLB_SCORE_FIRST": "20658",
    "MLB_SCORE_1ST_INN": "20659",
    "MLB_RHE": "20660",
    "MLB_HRR_PLAYER": "20661",
    "MLB_K_THROWN": "20662",
    "MLB_BASES_PLAYER": "20695",
    "MLB_HITS_PLAYER": "20696",
    "MLB_RBI_PLAYER": "20697",
    "MLB_RUNS_PLAYER": "20698",
    "MLB_SINGLES_PLAYER": "20699",
    "MLB_DOUBLES_PLAYER": "20700",
    "MLB_SB_PLAYER": "20701",
    "MLB_ERA": "21190",
    "MLB_OUTS": "21191",
    "MLB_HITS_ALLOWED": "21192",
    "MLB_WALKS_ALLOWED": "21193",
    # Baseball International
    "JAPAN_NPB": "902",
    "KOREA_KBO": "954",
    "TAIWAN_CPBL": "955",
    # Basketball
    "NBA": "3",
    "NBA_1H": "122",
    "NBA_1Q": "25063",
    "NBA_2Q": "25064",
    "NBA_3Q": "25065",
    "NBA_TEAM_TOTALS": "1673",
    "NBA_1H_TEAM_TOTALS": "1674",
    "NBA_ALT_LINES": "25037",
    "NCAABM": "4",
    "NCAABW": "29",
    "NCAABW_1H": "31",
    "NCAABW_1Q": "25482",
    "NCAABW_TEAM_TOTALS": "1687",
    # Basketball Props
    "NBA_PTP": "21097",
    "NBA_PTR": "21100",
    "NBA_PTA": "21098",
    "NBA_PTRA": "21099",
    "NBA_REB": "21101",
    "NBA_RA": "21095",
    "NBA_AST": "21094",
    "NBA_3PT": "21104",
    "NBA_BLK": "21096",
    "NBA_STL": "21103",
    "NBA_SB": "21102",
    # Hockey
    "NHL": "7",
    "NHL_GRAND_SALAMI": "25062",
    "NHL_60MIN": "384",
    "NHL_3WAY": "25035",
    "NHL_1P": "383",
    "NHL_2P": "20847",
    "NHL_3P": "20848",
    "NHL_TEAM_TOTALS": "1672",
    "NHL_ALT": "20826",
    "AHL": "1577",
    # Hockey Props
    "NHL_POINTS": "20842",
    "NHL_ASSISTS": "20841",
    "NHL_SOG": "20843",
    "NHL_SAVES": "21065",
    "NHL_FGS": "20833",
    # Boxing / MMA
    "BOXING": "10",
    "MMA": "70",
    # Golf
    "PGA_CHAMPIONSHIP_2026": "264",
    "PGA_VALERO_WIN": "151",
    "PGA_VALERO_MATCHUPS": "640",
    # Tennis
    "ATP_CLAY_COURT": "656",
    "ATP_HASSAN": "1871",
    "ATP_TIRIAC": "24993",
    "WTA_CHARLESTON": "25011",
    "WTA_COLSANITAS": "434",
    # Soccer
    "EPL": "276",
    "LA_LIGA": "278",
    "SERIE_A": "277",
    "BUNDESLIGA": "339",
    "LIGUE_1": "369",
    "MLS": "275",
    "UCL": "335",
    "UEL": "341",
}


# ═══════════════════════════════════════════════════════════════
#  CHROME VERSION DETECTION  (same as browser.py)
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


# ═══════════════════════════════════════════════════════════════
#  CHROME OPTIONS  (same as browser.py)
# ═══════════════════════════════════════════════════════════════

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

    return opts


# ═══════════════════════════════════════════════════════════════
#  BROWSER LOGIN — driver stays alive forever
# ═══════════════════════════════════════════════════════════════

def create_pf_driver(headless=True, max_retries=5):
    """
    Creates a Chrome driver, logs into PlayerFantasy, returns the LIVE driver.
    Driver stays open for all subsequent page fetches (same as BetWar pattern).
    """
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
            time.sleep(3)

            # Wait for login form to appear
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
            time.sleep(3)

            # Verify login by checking for logout link or player info
            page_source = driver.page_source
            if "lnkLogout" in page_source or "LogOut.aspx" in page_source:
                print(f"[PF] ✅ Login successful! Driver kept alive.")
                return driver
            elif "Welcome" in driver.current_url or "wager" in driver.current_url:
                print(f"[PF] ✅ Login successful (redirected to {driver.current_url})")
                return driver
            else:
                print(f"[PF] ⚠️ Login unclear — current URL: {driver.current_url}")
                if "ctlLogin" in page_source:
                    raise Exception("Still on login page — credentials may be wrong")
                print("[PF] ℹ️ Proceeding anyway...")
                return driver

        except Exception as e:
            print(f"[PF] ❌ Login attempt {attempt} failed: {str(e)[:150]}")

            if attempt >= 3:
                print("[PF] 💀 3 consecutive login failures — force killing process...")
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
#  NAVIGATE TO SPORTS PAGE & EXTRACT ASP.NET FIELDS
# ═══════════════════════════════════════════════════════════════

def navigate_to_sports_page(driver):
    """Navigate to CreateSports.aspx and return the page source."""
    print("[PF] 📡 Navigating to Sports page...")
    driver.get(f"{PF_SPORTS_URL}?WT=0")
    time.sleep(2)
    return driver.page_source


def extract_aspnet_fields(page_source):
    """Extract ASP.NET hidden fields from page source."""
    soup = BeautifulSoup(page_source, "html.parser")
    fields = {}
    for name in ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION",
                 "__EVENTTARGET", "__EVENTARGUMENT"):
        el = soup.find("input", {"name": name})
        fields[name] = el["value"] if el else ""
    return fields


# ═══════════════════════════════════════════════════════════════
#  FETCH LEAGUE — JS fetch() inside the live browser
# ═══════════════════════════════════════════════════════════════

def fetch_league_html(driver, league_id, continue_button_index=None):
    """
    Select a league checkbox and click Continue via JS fetch() in the browser.
    Returns the schedule page HTML.
    Same pattern as BetWar's call_api_with_driver().
    """
    # Navigate to sports page for fresh ViewState
    sports_html = navigate_to_sports_page(driver)
    soup = BeautifulSoup(sports_html, "html.parser")

    # Verify league checkbox exists
    checkbox = soup.find("input", {"name": f"lg_{league_id}"})
    if not checkbox:
        raise Exception(f"[PF] League {league_id} not found on sports page")

    # Find the correct Continue button
    if continue_button_index is None:
        continue_button_index = _find_continue_button(soup, checkbox)

    continue_name = f"ctl00$WagerContent$btn_Continue_{continue_button_index}"

    # Extract ASP.NET fields
    fields = extract_aspnet_fields(sports_html)

    # Build form data
    form_data = {
        "__EVENTTARGET": "",
        "__EVENTARGUMENT": "",
        "__VIEWSTATE": fields.get("__VIEWSTATE", ""),
        "__VIEWSTATEGENERATOR": fields.get("__VIEWSTATEGENERATOR", ""),
        "__EVENTVALIDATION": fields.get("__EVENTVALIDATION", ""),
        f"lg_{league_id}": league_id,
        continue_name: "Continue",
    }

    # Submit via JS fetch() inside the browser (same-origin, keeps cookies/session)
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
                headers: {{
                    "Content-Type": "application/x-www-form-urlencoded",
                }},
                body: params.toString()
            }});

            const status = response.status;
            const text = await response.text();

            return JSON.stringify({{
                "status": status,
                "body": text
            }});
        }} catch (error) {{
            return JSON.stringify({{
                "status": 0,
                "error": error.toString()
            }});
        }}
    }})();
    """

    print(f"[PF] 📡 Fetching league {league_id} (button: {continue_name})...")
    start = time.time()
    result_json = driver.execute_script(script)
    duration = time.time() - start
    result = json.loads(result_json)

    status = result.get("status", 0)
    body = result.get("body", "")
    error = result.get("error", "")

    if error:
        raise RuntimeError(f"[PF] JS fetch error: {error}")

    if status != 200:
        raise RuntimeError(f"[PF] League fetch failed: HTTP {status}")

    print(f"[PF] ✅ Fetched league {league_id} in {duration:.2f}s")

    # Check if session expired (redirected to login)
    if "ctlLogin" in body and "BtnSubmit" in body:
        raise RuntimeError("[PF] AUTH_EXPIRED — session lost, need relogin")

    return body


def _find_continue_button(soup, checkbox_element):
    """Find which Continue button index corresponds to this league checkbox."""
    buttons = soup.find_all("input", {"value": "Continue", "type": "submit"})
    all_inputs = soup.find_all("input")

    checkbox_pos = None
    for i, inp in enumerate(all_inputs):
        if inp.get("name") == checkbox_element.get("name"):
            checkbox_pos = i
            break

    if checkbox_pos is None:
        return 1

    for btn in buttons:
        btn_name = btn.get("name", "")
        match = re.search(r"btn_Continue_(\d+)", btn_name)
        if not match:
            continue
        idx = int(match.group(1))

        btn_pos = None
        for i, inp in enumerate(all_inputs):
            if inp.get("name") == btn_name:
                btn_pos = i
                break

        if btn_pos is not None and btn_pos > checkbox_pos:
            return idx

    return 1


# ═══════════════════════════════════════════════════════════════
#  HTML → JSON PARSER
# ═══════════════════════════════════════════════════════════════

def parse_schedule_html(html: str) -> dict:
    """
    Parse the SplitSchedule HTML response into clean JSON.

    Returns:
    {
        "league_name": "MLB - 1ST FIVE INNINGS",
        "lines_from": "03-30-2026 16:53:21",
        "games": [
            {
                "game_id": "6475431",
                "date": "Mar 30",
                "time": "6:40 PM",
                "visitor": {
                    "rotation": 1901,
                    "name": "1H WASHINGTON NATIONALS",
                    "pitcher": "F GRIFFIN -L",
                    "moneyline": {"odds": 125, "value": "4_6475431_0_125"},
                    "total": {"line": 5.0, "odds": -120, "side": "over", "value": "..."},
                    "spread": {"line": 0.5, "odds": -105, "value": "..."}
                },
                "home": { ... }
            },
        ]
    }
    """
    soup = BeautifulSoup(html, "html.parser")
    result = {"league_name": "", "lines_from": "", "games": []}

    # Extract league name
    card_header = soup.find("div", class_="card-header")
    if card_header:
        float_start = card_header.find("div", class_="float-start")
        if float_start:
            result["league_name"] = float_start.get_text(strip=True)
            img = float_start.find("img")
            if img:
                alt = img.get("alt", "")
                name = float_start.get_text(strip=True)
                if name.startswith(alt):
                    name = name[len(alt):].strip()
                result["league_name"] = name or alt

        float_end = card_header.find("div", class_="float-end")
        if float_end:
            text = float_end.get_text(strip=True)
            match = re.search(r"Lines From:\s*(.+)", text)
            if match:
                result["lines_from"] = match.group(1).strip()

    # Find all game rows — games come in visitor/home pairs
    schedule_divs = soup.find_all("div", class_=re.compile(r"ScheduleGame(Even|Over)"))

    for game_div in schedule_divs:
        rows = game_div.find_all("div", class_="row", recursive=False)
        if len(rows) < 2:
            continue

        visitor_row = rows[0]
        home_row = rows[1]

        visitor_data = _parse_team_row(visitor_row, is_visitor=True)
        home_data = _parse_team_row(home_row, is_visitor=False)

        if not visitor_data or not home_data:
            continue

        game_id = visitor_data.get("_game_id") or home_data.get("_game_id")

        game = {
            "game_id": game_id,
            "date": visitor_data.get("date", ""),
            "time": home_data.get("time", ""),
            "visitor": {
                "rotation": visitor_data.get("rotation"),
                "name": visitor_data.get("name", ""),
                "pitcher": visitor_data.get("pitcher", ""),
                "moneyline": visitor_data.get("moneyline"),
                "total": visitor_data.get("total"),
                "spread": visitor_data.get("spread"),
            },
            "home": {
                "rotation": home_data.get("rotation"),
                "name": home_data.get("name", ""),
                "pitcher": home_data.get("pitcher", ""),
                "moneyline": home_data.get("moneyline"),
                "total": home_data.get("total"),
                "spread": home_data.get("spread"),
            },
        }

        # Remove None fields
        for side in ("visitor", "home"):
            for field in list(game[side].keys()):
                if game[side][field] is None:
                    del game[side][field]

        result["games"].append(game)

    return result


def _parse_team_row(row, is_visitor=True):
    """Parse a single team row (visitor or home) from the schedule."""
    data = {}

    # Column 1: Date or Time (col-2)
    date_col = row.find("div", class_="col-2")
    if date_col:
        text = date_col.get_text(strip=True)
        if is_visitor:
            data["date"] = text
        else:
            data["time"] = text

    # Column 2: Team name (col-4)
    team_col = row.find("div", class_="col-4")
    if team_col:
        team_text = team_col.get_text(strip=True)

        # Extract rotation number and team name
        rot_match = re.match(r"(\d{3,5})\s+(.+?)(?:\s*$)", team_text)
        if rot_match:
            data["rotation"] = int(rot_match.group(1))
            rest = rot_match.group(2)
        else:
            rest = team_text

        # Extract pitcher (in the float-end span)
        pitcher_span = team_col.find("span", class_=re.compile(r"float-end"))
        if pitcher_span:
            data["pitcher"] = pitcher_span.get_text(strip=True)
            pitcher_text = data["pitcher"]
            if pitcher_text in rest:
                rest = rest.replace(pitcher_text, "").strip()

        data["name"] = rest.strip()

    # Betting columns (col-2 with checkboxes)
    bet_cols = row.find_all("div", class_="col-2")
    bet_cols_with_checkboxes = [c for c in bet_cols if c.find("input", {"type": "checkbox"})]

    for col in bet_cols_with_checkboxes:
        checkbox = col.find("input", {"type": "checkbox"})
        if not checkbox:
            continue

        value = checkbox.get("value", "")
        parts = value.split("_")
        if len(parts) != 4:
            continue

        bet_type_code = int(parts[0])
        game_id = parts[1]
        base = parts[2]
        price = parts[3]

        data["_game_id"] = game_id

        try:
            odds_val = int(price)
        except ValueError:
            odds_val = price

        try:
            base_val = float(base)
        except ValueError:
            base_val = base

        # 0=visitor spread, 1=home spread, 2=over, 3=under, 4=visitor ML, 5=home ML
        if bet_type_code == 4:
            data["moneyline"] = {"odds": odds_val, "value": value}
        elif bet_type_code == 5:
            data["moneyline"] = {"odds": odds_val, "value": value}
        elif bet_type_code == 2:
            data["total"] = {"line": abs(base_val), "odds": odds_val, "side": "over", "value": value}
        elif bet_type_code == 3:
            data["total"] = {"line": abs(base_val), "odds": odds_val, "side": "under", "value": value}
        elif bet_type_code == 0:
            data["spread"] = {"line": base_val, "odds": odds_val, "value": value}
        elif bet_type_code == 1:
            data["spread"] = {"line": base_val, "odds": odds_val, "value": value}

    return data


# ═══════════════════════════════════════════════════════════════
#  HIGH-LEVEL: FETCH + PARSE
# ═══════════════════════════════════════════════════════════════

def get_league_data(driver, league_id: str) -> dict:
    """Fetch a league schedule and return parsed JSON."""
    html = fetch_league_html(driver, league_id)
    return parse_schedule_html(html)


def get_league_by_name(driver, name: str) -> dict:
    """Fetch by league config name (e.g. 'MLB_1H', 'NBA', 'NHL')."""
    league_id = PF_LEAGUE_IDS.get(name.upper())
    if not league_id:
        raise ValueError(f"Unknown league: {name}. Available: {list(PF_LEAGUE_IDS.keys())}")
    return get_league_data(driver, league_id)


def get_multiple_leagues(driver, league_ids: list) -> list:
    """Fetch multiple leagues and return list of parsed results."""
    results = []
    for lid in league_ids:
        try:
            data = get_league_data(driver, lid)
            results.append(data)
            time.sleep(0.5)
        except Exception as e:
            print(f"[PF] ❌ Error fetching league {lid}: {e}")
            results.append({"league_id": lid, "error": str(e), "games": []})
    return results


# ═══════════════════════════════════════════════════════════════
#  STANDALONE USAGE
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    driver = None
    try:
        driver = create_pf_driver(headless=True)

        # Fetch MLB 1st Five Innings (league 765)
        print("\n📡 Fetching MLB - 1ST FIVE INNINGS (765)...")
        data = get_league_data(driver, "765")

        print(f"\n✅ League: {data['league_name']}")
        print(f"📅 Lines from: {data['lines_from']}")
        print(f"🎮 Games found: {len(data['games'])}")
        print("\n" + json.dumps(data, indent=2))

    except Exception as e:
        print(f"❌ Error: {e}")
        import traceback
        traceback.print_exc()
    finally:
        if driver:
            try:
                driver.quit()
            except Exception:
                pass
            print("[PF] Driver closed")