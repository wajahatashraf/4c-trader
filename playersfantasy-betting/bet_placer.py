# bet_placer.py
# ─────────────────────────────────────────────────────────────
# Bet placement on PlayerFantasy via ASP.NET form POSTs
#
# PF Bet Placement Flow (from network captures):
#   1. CreateSports.aspx  → POST league checkboxes + Continue
#   2. CreateWager.aspx?WT=0&lg={league_id}&sel={checkbox_value}
#      → This page shows the bet slip with the selected wager
#   3. CreateWager.aspx POST → Submit the wager amount + confirm
#   4. ConfirmWager.aspx?WT=0 → Final confirmation page
#
# The "sel" parameter is the checkbox value from the schedule
# (e.g. "0_6486570_5.5_-110" = betCode_gameId_handicap_odds)
# ─────────────────────────────────────────────────────────────

import json
import re
import time

from bs4 import BeautifulSoup

import timings
from browser import (
    navigate_to_sports_page,
    extract_aspnet_fields,
    js_post_form,
)
from config import (
    PF_BASE_URL,
    PF_SPORTS_URL,
    PF_WAGER_URL,
    PF_CONFIRM_URL,
    PF_SPORT_LEAGUES,
)
from game_matcher import fetch_live_games
from odds import format_odds, odds_within_tolerance, extract_line_data
from session import lock, relogin
from telegram import (
    send_telegram_message,
    send_failed_bet_message,
    send_bet_success_notification,
    send_bet_failure_notification,
)


# ═══════════════════════════════════════════════════════════════
#  PLACE BET
# ═══════════════════════════════════════════════════════════════

def place_bet(game, bet_to_place, attempt=1, max_attempts=3,
              start_time=None, is_aggregator_bet=False):
    """
    Place a bet on PlayerFantasy via the ASP.NET form flow.

    Steps:
        1. Extract the checkbox value (sel param) from the matched game
        2. Navigate to CreateWager.aspx with the sel param to load the bet slip
        3. Parse the bet slip page for the wager form fields
        4. POST the wager with the desired amount
        5. Parse ConfirmWager.aspx to verify success
    """
    import session

    print(f"[PF] 🎯 Placing bet (attempt {attempt}/{max_attempts}) | Aggregator: {is_aggregator_bet}")

    visitor = game["visitor"]
    home = game["home"]

    bet_type = bet_to_place.get("type")
    team = bet_to_place.get("team")
    amount = bet_to_place.get("amount", 0)

    sport_name = bet_to_place.get("sport_name")
    if sport_name:
        sport_name = sport_name.upper()

    expected_odds = bet_to_place.get("odds") or bet_to_place.get("oddds")
    expected_handicap = bet_to_place.get("handicap")

    # Get the checkbox value + actual odds from the game
    checkbox_value, actual_handicap, actual_odds = extract_line_data(game, bet_type, team)

    expected_vs_actual = {
        "expected_odds": expected_odds,
        "actual_odds": actual_odds,
        "expected_handicap": expected_handicap,
        "actual_handicap": actual_handicap,
    }

    # ── Validate odds ──
    odds_acceptable = _are_odds_acceptable(expected_odds, actual_odds, is_aggregator_bet)
    # Compare handicaps using absolute values — PF stores signed spreads
    if expected_handicap is None:
        handicap_match = True
    elif actual_handicap is not None:
        handicap_match = abs(abs(float(actual_handicap)) - abs(float(expected_handicap))) < 0.01
    else:
        handicap_match = False
    odds_changed = (
        expected_odds is not None
        and actual_odds is not None
        and int(expected_odds) != int(actual_odds)
    )

    if not odds_acceptable or not handicap_match:
        print(f"[PF] ❌ Validation failed: Odds acceptable={odds_acceptable}, Handicap match={handicap_match}")
        return _fail(game, bet_to_place, "Odds/Handicap mismatch - bet not placed",
                     expected_vs_actual, start_time, is_aggregator_bet)

    if not checkbox_value:
        return _fail(game, bet_to_place, f"No checkbox value found for {bet_type}/{team}",
                     expected_vs_actual, start_time, is_aggregator_bet)

    # ── Determine league_id for the URL ──
    league_id = _resolve_league_id(sport_name)
    if not league_id:
        return _fail(game, bet_to_place, f"Unknown league for sport: {sport_name}",
                     expected_vs_actual, start_time, is_aggregator_bet)

    print(f"[PF] 📋 Bet details:")
    print(f"     Checkbox value (sel): {checkbox_value}")
    print(f"     League ID: {league_id}")
    print(f"     Amount: ${amount}")

    try:
        with lock:
            # ═══════════════════════════════════════════════════════════
            # PF BET PLACEMENT FLOW (matches actual browser behavior):
            #
            #  Step 1: GET  CreateSports.aspx?WT=0
            #           → Loads the sport selection page, caches ViewState
            #
            #  Step 2: POST CreateSports.aspx?WT=0
            #           → Submit league checkbox + Continue button
            #           → Server responds with CreateWager.aspx (schedule)
            #
            #  Step 3: GET  CreateWager.aspx?WT=0&lg={id}&sel={checkbox_value}
            #           → Clicking a game checkbox navigates here
            #           → Loads the bet slip with the selected wager
            #
            #  Step 4: POST CreateWager.aspx?WT=0
            #           → Submit the amount + Continue
            #           → Server responds with ConfirmWager.aspx
            #
            #  Step 5: POST ConfirmWager.aspx?WT=0
            #           → Final "Place Bet" confirmation
            # ═══════════════════════════════════════════════════════════

            # ─── STEP 1: Load CreateSports.aspx to get ViewState ───
            print(f"[PF] 📡 Step 1: Loading sports page...")

            from selenium.webdriver.common.by import By
            from selenium.webdriver.support.ui import WebDriverWait
            from selenium.webdriver.support import expected_conditions as EC
            wait = WebDriverWait(session.driver, 10)

            with timings.timed("p1_sports_get"):
                session.driver.get(f"{PF_SPORTS_URL}?WT=0")

                # Wait for page to load (any Continue button means sports page is ready)
                try:
                    wait.until(EC.presence_of_element_located(
                        (By.CSS_SELECTOR, "input[type='submit'][value='Continue']")
                    ))
                except Exception:
                    time.sleep(0.5)

                sports_html = session.driver.page_source

            if "ctlLogin" in sports_html and "BtnSubmit" in sports_html:
                raise RuntimeError("AUTH_EXPIRED: redirected to login on sports page")

            with timings.timed("p1_parse"):
                sports_fields = extract_aspnet_fields(sports_html)
                sports_soup = BeautifulSoup(sports_html, "html.parser")

            # Verify the league checkbox exists
            league_cb = sports_soup.find("input", {"name": f"lg_{league_id}"})
            if not league_cb:
                return _fail(game, bet_to_place,
                             f"League lg_{league_id} not found on sports page",
                             expected_vs_actual, start_time, is_aggregator_bet)

            # ─── STEP 2: POST sports page with league + Continue ───
            section_idx = PF_SPORT_LEAGUES.get(sport_name, (None, None))[1]
            if section_idx is None:
                return _fail(game, bet_to_place,
                             f"No section index for sport: {sport_name}",
                             expected_vs_actual, start_time, is_aggregator_bet)

            continue_name = f"ctl00$WagerContent$btn_Continue_{section_idx}"
            sports_form = {
                "__EVENTTARGET": "",
                "__EVENTARGUMENT": "",
                "__VIEWSTATE": sports_fields.get("__VIEWSTATE", ""),
                "__VIEWSTATEGENERATOR": sports_fields.get("__VIEWSTATEGENERATOR", ""),
                "__EVENTVALIDATION": sports_fields.get("__EVENTVALIDATION", ""),
                f"lg_{league_id}": league_id,
                continue_name: "Continue",
            }

            print(f"[PF] 📡 Step 2: POSTing sports page (league {league_id}, section {section_idx})...")
            _, schedule_html, dur = js_post_form(
                session.driver, f"{PF_SPORTS_URL}?WT=0", sports_form
            )
            timings.record("p2_sports_post", dur)
            print(f"[PF] ✅ Step 2: Schedule loaded in {dur:.2f}s")

            if "ctlLogin" in schedule_html and "BtnSubmit" in schedule_html:
                raise RuntimeError("AUTH_EXPIRED: redirected to login after sports POST")

            # ─── STEP 3: GET CreateWager.aspx with sel= parameter ───
            # This simulates clicking on the game checkbox in the schedule
            wager_url = f"{PF_WAGER_URL}?WT=0&lg={league_id}&sel={checkbox_value}"
            print(f"[PF] 📡 Step 3: Loading bet slip: {wager_url}")

            with timings.timed("p3_betslip_get"):
                session.driver.get(wager_url)

                # Wait for bet slip to load (amount field means it's ready)
                try:
                    wait.until(EC.presence_of_element_located(
                        (By.NAME, "WAMT_")
                    ))
                except Exception:
                    time.sleep(0.5)

                betslip_html = session.driver.page_source

            if "ctlLogin" in betslip_html and "BtnSubmit" in betslip_html:
                raise RuntimeError("AUTH_EXPIRED: redirected to login on bet slip page")

            # ─── STEP 4: Fill amount and click Continue using Selenium ───
            # IMPORTANT: We must use Selenium's native interaction here, NOT fetch().
            # The sel= URL parameter in Step 3 established the game selection in the
            # ASP.NET page's server-side state.

            _fill_start = time.time()

            # Find and fill the amount field
            try:
                amount_el = wait.until(EC.presence_of_element_located(
                    (By.NAME, "WAMT_")
                ))
            except Exception:
                amount_el = None
                text_inputs = session.driver.find_elements(By.CSS_SELECTOR, "input[type='text']")
                if text_inputs:
                    amount_el = text_inputs[0]

            if not amount_el:
                # Debug: dump page
                betslip_html = session.driver.page_source
                page_text = BeautifulSoup(betslip_html, "html.parser").get_text(strip=True)[:300]
                return _fail(game, bet_to_place,
                             f"Could not find amount field on bet slip. Page: {page_text}",
                             expected_vs_actual, start_time, is_aggregator_bet)

            print(f"[PF] 💰 Found amount field: {amount_el.get_attribute('name')}")
            amount_el.clear()
            amount_el.send_keys(str(amount))
            print(f"[PF] 💰 Entered amount: ${amount}")

            # Select "Risk" radio button
            try:
                # Find all RISKWIN radio buttons and their labels
                all_radios = session.driver.find_elements(
                    By.CSS_SELECTOR, "input[name='RISKWIN']"
                )
                radio_info = []
                for r in all_radios:
                    val = r.get_attribute('value')
                    selected = r.is_selected()
                    # Try to get the label text for this radio
                    rid = r.get_attribute('id')
                    label_text = ""
                    if rid:
                        labels = session.driver.find_elements(By.CSS_SELECTOR, f"label[for='{rid}']")
                        if labels:
                            label_text = labels[0].text.strip()
                    # If no label found via for=, check parent/sibling text
                    if not label_text:
                        try:
                            parent = r.find_element(By.XPATH, "..")
                            label_text = parent.text.strip()
                        except Exception:
                            pass
                    radio_info.append((val, selected, label_text))
                print(f"[PF] 🔍 RISKWIN radios: {radio_info}")

                # Find the "Risk" radio by label text
                risk_radio = None
                for r in all_radios:
                    val = r.get_attribute('value')
                    rid = r.get_attribute('id')
                    label_text = ""
                    if rid:
                        labels = session.driver.find_elements(By.CSS_SELECTOR, f"label[for='{rid}']")
                        if labels:
                            label_text = labels[0].text.strip().lower()
                    if not label_text:
                        try:
                            parent = r.find_element(By.XPATH, "..")
                            label_text = parent.text.strip().lower()
                        except Exception:
                            pass
                    if "risk" in label_text:
                        risk_radio = r
                        break

                # Fallback: try value='0' (common convention for Risk)
                if not risk_radio:
                    for r in all_radios:
                        if r.get_attribute('value') == '0':
                            risk_radio = r
                            break

                if risk_radio:
                    if not risk_radio.is_selected():
                        session.driver.execute_script("arguments[0].click();", risk_radio)
                        print(f"[PF] 🔘 Selected 'Risk' radio (value={risk_radio.get_attribute('value')}) via JS")
                    else:
                        print(f"[PF] 🔘 'Risk' radio already selected (value={risk_radio.get_attribute('value')})")
                else:
                    print("[PF] ⚠️ Could not find Risk radio — proceeding with default")
            except Exception as e:
                print(f"[PF] ⚠️ Could not select RISKWIN radio: {e}")

            timings.record("p4_fill", time.time() - _fill_start)

            # Click the Continue button
            continue_btns = session.driver.find_elements(
                By.CSS_SELECTOR, "input[type='submit'][value='Continue']"
            )
            if not continue_btns:
                continue_btns = session.driver.find_elements(
                    By.CSS_SELECTOR, "input[type='submit']"
                )
            continue_btn = continue_btns[0] if continue_btns else None

            if not continue_btn:
                return _fail(game, bet_to_place, "No Continue button on bet slip",
                             expected_vs_actual, start_time, is_aggregator_bet)

            print(f"[PF] 🔘 Clicking Continue: {continue_btn.get_attribute('name')}={continue_btn.get_attribute('value')}")
            submit_start = time.time()
            continue_btn.click()

            # Wait for page change (ConfirmWager or error)
            try:
                # Wait until form action changes or a password field appears
                WebDriverWait(session.driver, 5).until(
                    lambda d: "confirmwager" in d.page_source.lower() or
                              d.find_elements(By.CSS_SELECTOR, "input[type='password']")
                )
            except Exception:
                time.sleep(0.5)

            submit_duration = time.time() - submit_start
            timings.record("p4_submit", submit_duration)
            confirm_html = session.driver.page_source
            current_url = session.driver.current_url
            print(f"[PF] ✅ Step 4: Form submitted in {submit_duration:.2f}s")
            print(f"[PF] 📄 Current URL after submit: {current_url}")

            # ─── STEP 5: Handle the confirmation page ───
            result = _parse_confirmation(confirm_html, session.driver, game, bet_to_place)

            if result["success"]:
                print("[PF] ✅ Bet placed successfully!")
                time_taken = time.time() - start_time if start_time else None
                send_bet_success_notification(
                    game, bet_to_place,
                    time_taken=time_taken,
                    expected_vs_actual=expected_vs_actual if odds_changed else None,
                    is_aggregator_bet=is_aggregator_bet,
                )
                return result

            # Check for wager limit
            if result.get("wager_limit"):
                wager_limit = result["wager_limit"]
                print(f"[PF] ⚠️ Wager limit: ${wager_limit}")

                if attempt < max_attempts:
                    reduced_amount = wager_limit - 100
                    print(f"[PF] 💡 Retrying with ${reduced_amount:.2f}")
                    reduced_bet = dict(bet_to_place)
                    reduced_bet["amount"] = reduced_amount
                    reduced_bet["_wager_limit"] = wager_limit

                    live_games = fetch_live_games(sport=sport_name)
                    refreshed_game = live_games.get(game["game_id"])
                    if refreshed_game:
                        return place_bet(refreshed_game, reduced_bet, attempt + 1, max_attempts,
                                         start_time, is_aggregator_bet)

                return _fail(game, bet_to_place, f"Wager limit: ${wager_limit}",
                             expected_vs_actual, start_time, is_aggregator_bet)

            # Other error — DO NOT relogin, this is a wager-level issue not a session issue
            error_msg = result.get("error", "Unknown error on confirmation page")
            page_preview = result.get("page_preview", "")
            print(f"[PF] ❌ Bet failed: {error_msg}")

            # Send debug info to Telegram so we can see what the page actually returned
            _send_debug_notification(game, bet_to_place, error_msg, page_preview,
                                     start_time, is_aggregator_bet)

            return {"success": False, "error": error_msg, "page_preview": page_preview}

    except RuntimeError as e:
        err = str(e)
        print(f"[PF] ❌ Wager flow error: {err}")
        if "AUTH_EXPIRED" in err or "SERVER_500" in err:
            if attempt < max_attempts:
                return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                          start_time, is_aggregator_bet)
        return _fail(game, bet_to_place, f"Wager flow error: {err}",
                     expected_vs_actual, start_time, is_aggregator_bet)

    except Exception as e:
        print(f"[PF] ❌ Exception placing bet: {e}")
        # Don't relogin on generic exceptions — just fail and report
        error_result = {"success": False, "error": str(e)}
        time_taken = time.time() - start_time if start_time else None
        send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                      time_taken=time_taken, is_aggregator_bet=is_aggregator_bet)
        return error_result


# ═══════════════════════════════════════════════════════════════
#  CONFIRMATION PAGE PARSER
# ═══════════════════════════════════════════════════════════════

def _parse_confirmation(html, driver, game, bet_to_place):
    """
    Parse the page after submitting the wager amount.
    If we're on ConfirmWager.aspx, enter password and click Place Bet using Selenium.

    Returns: {success: bool, error: str, wager_limit: float|None, page_preview: str}
    """
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    from config import PF_PASSWORD

    soup = BeautifulSoup(html, "html.parser")
    page_text = soup.get_text(separator=" ", strip=True)
    page_text_lower = page_text.lower()
    page_preview = page_text[:500]

    # ── Check form action to determine which page we're on ──
    form_el = soup.find("form", {"id": "aspnetForm"})
    form_action = form_el.get("action", "").lower() if form_el else ""

    print(f"[PF] 📄 Form action: {form_action}")
    print(f"[PF] 📄 Page text preview: {page_preview[:200]}")

    # ── Check for EXPLICIT error elements ──
    error_span = soup.find("span", {"id": re.compile(r"lblError|lblMessage|ErrorMessage", re.I)})
    if not error_span:
        error_span = soup.find("div", {"id": re.compile(r"pnlError|divError|ErrorPanel", re.I)})
    if not error_span:
        error_span = soup.find(["span", "div"], class_=re.compile(r"^(error-message|alert-danger|validation-error)$", re.I))

    if error_span:
        error_text = error_span.get_text(strip=True)
        if error_text:
            print(f"[PF] ❌ Error element found: {error_text}")
            limit_match = re.search(r'\$(\d+(?:\.\d+)?)', error_text)
            if "limit" in error_text.lower() or "maximum" in error_text.lower():
                wager_limit = float(limit_match.group(1)) if limit_match else None
                return {"success": False, "error": error_text, "wager_limit": wager_limit,
                        "page_preview": page_preview}
            if "minimum" in error_text.lower():
                return {"success": False, "error": error_text, "page_preview": page_preview}
            return {"success": False, "error": error_text, "page_preview": page_preview}

    # ── Check if we're on ConfirmWager.aspx ──
    on_confirm_page = "confirmwager" in form_action or "confirmwager" in driver.current_url.lower()

    if on_confirm_page:
        print("[PF] 📋 Step 5: On ConfirmWager page — entering password and placing bet...")
        _confirm_start = time.time()

        try:
            wait = WebDriverWait(driver, 10)

            # ── Enter password ──
            # PF requires password confirmation before placing the bet
            password_field = None
            for selector in [
                "input[type='password']",
                "input[name*='Password']",
                "input[name*='password']",
                "input[id*='Password']",
                "input[id*='password']",
                "input[id*='txtPassword']",
            ]:
                try:
                    password_field = driver.find_element(By.CSS_SELECTOR, selector)
                    if password_field:
                        break
                except Exception:
                    continue

            if password_field:
                password_field.clear()
                password_field.send_keys(PF_PASSWORD)
                print(f"[PF] 🔑 Password entered")
            else:
                print(f"[PF] ⚠️ No password field found — proceeding without password")

            # ── Find and click the Place Bet / Continue button ──
            # First, log all submit buttons so we can see what's available
            all_submits = driver.find_elements(By.CSS_SELECTOR, "input[type='submit']")
            print(f"[PF] 🔍 Submit buttons on confirm page: {[(el.get_attribute('name'), el.get_attribute('value')) for el in all_submits]}")

            confirm_btn = None
            # Try specific button values first, then fall back
            for selector in [
                "input[type='submit'][value*='Place']",
                "input[type='submit'][value*='Accept']",
                "input[type='submit'][value*='Confirm']",
                "input[type='submit'][value='Continue']",
                "input[type='submit'][value*='Submit']",
            ]:
                elems = driver.find_elements(By.CSS_SELECTOR, selector)
                if elems:
                    confirm_btn = elems[0]
                    break

            # Fallback: first submit button that isn't Cancel
            if not confirm_btn and all_submits:
                for btn in all_submits:
                    val = (btn.get_attribute("value") or "").lower()
                    if "cancel" not in val:
                        confirm_btn = btn
                        break
                # Last resort: just use the first one
                if not confirm_btn:
                    confirm_btn = all_submits[0]

            if not confirm_btn:
                all_inputs = driver.find_elements(By.TAG_NAME, "input")
                input_info = [(el.get_attribute("name"), el.get_attribute("type"), el.get_attribute("value") or "") for el in all_inputs[:20]]
                print(f"[PF] 🔍 All inputs on confirm page: {input_info}")
                return {"success": False,
                        "error": "No confirm button found on ConfirmWager page",
                        "page_preview": page_preview}

            btn_name = confirm_btn.get_attribute("name")
            btn_value = confirm_btn.get_attribute("value")
            print(f"[PF] 🔘 Clicking confirm button: {btn_name}={btn_value}")

            confirm_btn.click()

            # Wait for page to change after placing bet
            try:
                WebDriverWait(driver, 5).until(
                    lambda d: "confirmwager" not in d.page_source.lower()[:500] or
                              "postwager" in d.page_source.lower()[:500] or
                              "accepted" in d.page_source.lower() or
                              "createsports" in d.page_source.lower()[:500]
                )
            except Exception:
                time.sleep(0.5)

            # Get the result page
            result_html = driver.page_source
            result_url = driver.current_url
            timings.record("p5_confirm", time.time() - _confirm_start)
            print(f"[PF] ✅ Step 5: Confirmation clicked. URL: {result_url}")

            return _parse_final_result(result_html)

        except Exception as e:
            timings.record("p5_confirm", time.time() - _confirm_start)
            print(f"[PF] ❌ Error on confirm page: {e}")
            return {"success": False, "error": f"Confirm page error: {e}",
                    "page_preview": page_preview}

    # ── Not on confirm page — check final result directly ──
    return _parse_final_result(html)


def _parse_final_result(html):
    """
    Parse the final page after all form submissions.
    Look for success/failure indicators.
    """
    soup = BeautifulSoup(html, "html.parser")
    page_text = soup.get_text(separator=" ", strip=True)
    page_text_lower = page_text.lower()
    page_preview = page_text[:500]

    # Success indicators — specific phrases that indicate a bet was placed
    success_patterns = [
        "wager accepted",
        "bet placed",
        "successfully placed",
        "your wager has been",
        "wager confirmed",
        "ticket number",
        "confirmation number",
        "wager #",
        "wager has been accepted",
    ]
    for pattern in success_patterns:
        if pattern in page_text_lower:
            ticket_match = re.search(r'(?:ticket|wager|confirmation)\s*#?\s*:?\s*(\d+)', page_text_lower)
            ticket_num = ticket_match.group(1) if ticket_match else None
            return {
                "success": True,
                "confirmation": ticket_num,
                "message": "Wager accepted",
                "page_preview": page_preview,
            }

    # If we're back on the sports selection page or on postwager, the wager went through
    form_el = soup.find("form", {"id": "aspnetForm"})
    form_action = form_el.get("action", "").lower() if form_el else ""
    if "postwager" in form_action:
        return {"success": True, "message": "Wager placed (PostWager page)",
                "page_preview": page_preview}
    if "createsports" in form_action or "select sport" in page_text_lower:
        return {"success": True, "message": "Redirected to sports page (wager accepted)",
                "page_preview": page_preview}

    # Explicit error messages in dedicated elements
    error_span = soup.find("span", {"id": re.compile(r"lblError|lblMessage|ErrorMessage", re.I)})
    if error_span:
        error_text = error_span.get_text(strip=True)
        if error_text:
            limit_match = re.search(r'\$(\d+(?:\.\d+)?)', error_text)
            if "limit" in error_text.lower() or "maximum" in error_text.lower():
                wager_limit = float(limit_match.group(1)) if limit_match else None
                return {"success": False, "error": error_text, "wager_limit": wager_limit,
                        "page_preview": page_preview}
            return {"success": False, "error": error_text, "page_preview": page_preview}

    # Unknown state — don't assume error, return with debug info
    print(f"[PF] ⚠️ Unknown page state. Form action: {form_action}")
    print(f"[PF] ⚠️ Page text preview: {page_preview[:300]}")
    return {"success": False,
            "error": f"Unknown page state (form_action={form_action})",
            "page_preview": page_preview}


# ═══════════════════════════════════════════════════════════════
#  PRIVATE HELPERS
# ═══════════════════════════════════════════════════════════════

def _resolve_league_id(sport_name):
    """Get the PF league_id for a sport name."""
    if not sport_name:
        return None
    sport_upper = sport_name.upper()
    if sport_upper in PF_SPORT_LEAGUES:
        return PF_SPORT_LEAGUES[sport_upper][0]
    return None


def _send_debug_notification(game, bet_to_place, error_msg, page_preview,
                             start_time, is_aggregator_bet):
    """Send a debug Telegram message with the page content so we can diagnose issues."""
    if is_aggregator_bet:
        print("[PF] 🔆 Aggregator bet — skipping debug notification")
        return

    visitor = game.get("visitor", {})
    home = game.get("home", {})
    matchup = f"{visitor.get('name', '')} @ {home.get('name', '')}"
    game_id = game.get("game_id", "unknown")

    bet_type = bet_to_place.get("type", "").upper()
    team = bet_to_place.get("team", "")
    amount = bet_to_place.get("amount", 0)
    time_taken = time.time() - start_time if start_time else None

    msg = f"🔍 <b>PF BET DEBUG</b>\n"
    msg += f"Game: {matchup}\n"
    msg += f"Match ID: {game_id}\n"
    msg += f"Bet: {bet_type} {team} ${amount}\n"
    msg += f"Error: {error_msg}\n"
    if time_taken is not None:
        msg += f"⏱️ Time: {time_taken:.2f}s\n"
    msg += f"\n📄 <b>Page preview:</b>\n"
    msg += f"<pre>{_escape_html(page_preview[:600])}</pre>"

    from telegram import route_notification
    route_notification(msg, amount)


def _escape_html(text):
    """Escape HTML special chars for Telegram HTML mode."""
    return (text
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;"))


def _are_odds_acceptable(expected, actual, is_aggregator):
    """Check if actual odds are acceptable vs expected."""
    if expected is None or actual is None:
        return expected is None
    exp_val, act_val = int(expected), int(actual)
    if exp_val == act_val:
        return True
    if is_aggregator:
        print(f"[PF] 🔆 Aggregator bet: exact match required. "
              f"Expected {format_odds(exp_val)} got {format_odds(act_val)} — REJECTED")
        return False
    if act_val >= exp_val:
        return True
    if odds_within_tolerance(act_val, exp_val, tolerance=3):
        print(f"[PF] ⚡ Odds within 3-cent tolerance "
              f"({format_odds(exp_val)} → {format_odds(act_val)}) — accepting")
        return True
    return False


def _fail(game, bet_to_place, error_msg, expected_vs_actual=None,
          start_time=None, is_aggregator_bet=False, response=None):
    """Build a failure result and send notification."""
    error_result = {"success": False, "error": error_msg}
    if response:
        error_result["response"] = response
    time_taken = time.time() - start_time if start_time else None
    send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                  time_taken=time_taken, is_aggregator_bet=is_aggregator_bet)
    return error_result


def _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                       start_time, is_aggregator_bet):
    """Relogin, refresh game, retry place_bet."""
    print(f"[PF] 🔄 Relogin and retry (attempt {attempt + 1}/{max_attempts})")
    relogin()
    time.sleep(1.5)
    live_games = fetch_live_games(sport=sport_name)
    refreshed_game = live_games.get(game["game_id"])
    if refreshed_game:
        return place_bet(refreshed_game, bet_to_place, attempt + 1, max_attempts,
                         start_time, is_aggregator_bet)
    error_result = {"success": False, "error": "Game no longer available after relogin"}
    time_taken = time.time() - start_time if start_time else None
    send_bet_failure_notification(game, bet_to_place, error_result,
                                  time_taken=time_taken, is_aggregator_bet=is_aggregator_bet)
    return error_result