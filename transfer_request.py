import time
import sys
import re
import logging
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import StaleElementReferenceException, TimeoutException

# -----------------------------------------------------------------------------
# CONFIGURATION & LOGGING
# -----------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[logging.FileHandler("admission_log.log"), logging.StreamHandler()]
)

from dotenv import load_dotenv
import os
# ... (imports remain the same)

# 1. DATABASE CONFIG
load_dotenv()
DB_CONFIG = {
    'user': os.getenv('DB_USER'),
    'password': os.getenv('DB_PASSWORD'),
    'host': os.getenv('DB_HOST'),
    'port': int(os.getenv('DB_PORT')),
    'database': os.getenv('DB_NAME'),
    'autocommit': True
}

# 2. CHROME CONFIG
CHROME_BINARY_PATH = "/usr/bin/chromium"  # Verify with 'which chromium'
CHROME_DRIVER_PATH = "/usr/bin/chromedriver"
USERNAME = os.getenv('SCHOOL_CODE')
PASSWORD = os.getenv('SCHOOL_PASSWORD')

chrome_options = Options()
chrome_options.binary_location = CHROME_BINARY_PATH
#chrome_options.add_argument("--headless=new") # ESSENTIAL for Apache/Linux Server
chrome_options.add_argument("--no-sandbox")
chrome_options.add_argument("--disable-dev-shm-usage")
chrome_options.add_argument("--window-size=1920,1080") # Better than 'maximized' in headless

# 3. INITIALIZE
service = Service(executable_path=CHROME_DRIVER_PATH)
driver = webdriver.Chrome(service=service, options=chrome_options)
wait = WebDriverWait(driver, 15)

# -----------------------------------------------------------------------------
# PART 1: SCRAPE CURRENT ADMISSIONS (Only who is fully admitted)
# -----------------------------------------------------------------------------
# We still need this to know who was ACCEPTED (so we don't request them again)
scraped_admissions = set()
try:
    import mariadb as db_driver
except ImportError:
    import pymysql as db_driver


try:
    # --- Login ---
    print("\n[*] 1. LOGGING IN...")
    driver.get("https://placement.education.go.ke/login")
    wait.until(EC.presence_of_element_located((By.ID, "username"))).send_keys(USERNAME)
    driver.find_element(By.ID, "password").send_keys(PASSWORD)
    driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()

    # --- OTP ---
    otp_header = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "h4.MuiTypography-root")))
    otp_code = otp_header.text.strip()
    otp_inputs = wait.until(
        EC.presence_of_all_elements_located((By.CSS_SELECTOR, "input[autocomplete='one-time-code']")))
    for i in range(len(otp_code)):
        otp_inputs[i].send_keys(otp_code[i])
    driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()

    # --- Scrape Admissions List ---
    print("[*] Navigating to Admissions List...")
    wait.until(EC.url_changes("https://placement.education.go.ke/login"))
    driver.get("https://placement.education.go.ke/dashboard/senior-school/admissions")

    # (Simplified Scroller logic for Admissions only)
    try:
        wait.until(EC.presence_of_element_located((By.CLASS_NAME, "MuiDataGrid-virtualScroller")))

        # Quick check of total count to know how much to scroll
        try:
            footer = driver.find_element(By.CLASS_NAME, "MuiTablePagination-displayedRows")
            total_records = int(footer.text.split(" of ")[-1])
        except:
            total_records = 50

        scroller = driver.find_element(By.CLASS_NAME, "MuiDataGrid-virtualScroller")
        last_scroll = 0

        while len(scraped_admissions) < total_records:
            rows = driver.find_elements(By.CSS_SELECTOR, '[data-field="assessment_number"]')
            for row in rows:
                val = row.text.strip()
                if val and val != "Assessment No.":
                    scraped_admissions.add(val)

            driver.execute_script("arguments[0].scrollTop += 500;", scroller)
            time.sleep(0.5)
            new_scroll = driver.execute_script("return arguments[0].scrollTop;", scroller)
            if new_scroll == last_scroll: break
            last_scroll = new_scroll
    except:
        print("[!] Warning: Could not scrape admissions list. Assuming 0 admitted.")

    print(f"[*] Found {len(scraped_admissions)} students currently admitted.")

    # -----------------------------------------------------------------------------
    # PART 2: DATABASE CHECKS (The New Logic)
    # -----------------------------------------------------------------------------
    print("\n[*] 2. CHECKING DATABASE STATE...")
    conn = db_driver.connect(**DB_CONFIG)
    cursor = conn.cursor()

    # A. Get all target students from 'students' table
    query_targets = """
                    SELECT s.assessment_no, s.admission_key
                    FROM students s
                    WHERE s.admitted = 1 \
                      AND s.commited = 0 \
                      AND s.admission_key IS NOT NULL\
                      AND s.adm_no IS NOT NULL; \
                    """
    cursor.execute(query_targets)
    targets_data = cursor.fetchall()  # List of (Assessment, Key)
    target_map = {str(row[0]): str(row[1]) for row in targets_data}

    # B. Get all ALREADY REQUESTED students from 'transfer_requests' table
    query_already_done = "SELECT assessment_no FROM transfer_requests;"
    cursor.execute(query_already_done)
    already_done_list = {str(row[0]) for row in cursor.fetchall()}

    # C. Calculate Missing
    # Missing = (Targets) - (Already Admitted on Web) - (Already Requested in Local DB)
    missing_ids = set(target_map.keys()) - scraped_admissions - already_done_list

    print(f"[*] Total Targets: {len(target_map)}")
    print(f"[*] Already Admitted (Web): {len(scraped_admissions.intersection(target_map.keys()))}")
    print(f"[*] Already Requested (DB): {len(already_done_list.intersection(target_map.keys()))}")
    print(f"[*] NEW REQUESTS TO SEND: {len(missing_ids)}")

    # -----------------------------------------------------------------------------
    # PART 3: PROCESS AND RECORD
    # -----------------------------------------------------------------------------
    if len(missing_ids) > 0:
        print("\n[*] 3. EXECUTING TRANSFERS...")

        # Navigate to Transfer Page
        driver.get("https://placement.education.go.ke/dashboard/senior-school/transfer-request")
        time.sleep(3)

        count = 0
        for assess_no in missing_ids:
            adm_key = target_map.get(assess_no)
            count += 1

            print(f"   [{count}/{len(missing_ids)}] Processing: {assess_no}...")

            try:
                # --- SELENIUM ACTIONS ---
                # 1. Click New
                new_req_btn = wait.until(
                    EC.element_to_be_clickable((By.XPATH, "//button[contains(., 'New Transfer Request')]")))
                new_req_btn.click()

                # 2. Wait for Modal
                wait.until(
                    EC.visibility_of_element_located((By.XPATH, "//div[contains(@class, 'MuiDialogContent-root')]")))

                # 3. Fill Form
                assess_input = driver.find_element(By.XPATH,
                                                   "//label[text()='Assessment Number']/following-sibling::div//input")
                assess_input.click()
                assess_input.clear()
                assess_input.send_keys(assess_no)

                key_input = driver.find_element(By.XPATH,
                                                "//label[text()='Admission Key']/following-sibling::div//input")
                key_input.click()
                key_input.clear()
                key_input.send_keys(adm_key)

                reason_input = driver.find_element(By.XPATH,
                                                   "//label[text()='Reason']/following-sibling::div//textarea[1]")
                reason_input.send_keys("Parent Request")

                # 4. Submit
                submit_btn = driver.find_element(By.XPATH,
                                                 "//div[contains(@class, 'MuiDialogActions-root')]//button[contains(text(), 'Submit') or contains(text(), 'Save')]")
                submit_btn.click()

                # 5. Wait for Success (Modal closes)
                wait.until(
                    EC.invisibility_of_element_located((By.XPATH, "//div[contains(@class, 'MuiDialogContent-root')]")))

                # --- DATABASE LOGGING (Success!) ---
                # Only insert if Selenium didn't crash above
                try:
                    insert_query = "INSERT INTO transfer_requests (assessment_no) VALUES (%s)"
                    cursor.execute(insert_query, (assess_no,))
                    conn.commit()  # Important: Save changes immediately
                    print(f"      -> SUCCESS: Request sent & logged to DB.")
                except Exception as db_err:
                    print(f"      [!] Web success, but DB insert failed: {db_err}")

                time.sleep(1)  # Polite pause

            except Exception as e:
                print(f"      [!] FAILED: {e}")
                # Don't insert into DB here, so we try again next time
                try:
                    driver.refresh()
                    time.sleep(3)
                except:
                    pass

    else:
        print("[*] No new students to process.")

    conn.close()

except Exception as e:
    print(f"[CRITICAL ERROR] {e}")

finally:
    driver.quit()
    print("\n[=] Job Complete.")