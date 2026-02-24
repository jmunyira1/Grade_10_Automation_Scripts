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
chrome_options.add_argument("--headless=new") # ESSENTIAL for Apache/Linux Server
chrome_options.add_argument("--no-sandbox")
chrome_options.add_argument("--disable-dev-shm-usage")
chrome_options.add_argument("--window-size=1920,1080") # Better than 'maximized' in headless

# 3. INITIALIZE
service = Service(executable_path=CHROME_DRIVER_PATH)
driver = webdriver.Chrome(service=service, options=chrome_options)
wait = WebDriverWait(driver, 15)

# ... (Database connection and main loop logic)
# -----------------------------------------------------------------------------
# DATABASE CONNECT & LOAD TARGETS
# -----------------------------------------------------------------------------
try:
    import mariadb as db_driver
except ImportError:
    import pymysql as db_driver

targets = {}
try:
    conn = db_driver.connect(**DB_CONFIG)
    cursor = conn.cursor()

    query = """
            SELECT assessment_no, admission_key, name
            FROM students
            WHERE admitted = 1 \
              AND commited = 0
              AND admission_key IS NOT NULL \
            """
    cursor.execute(query)
    for row in cursor.fetchall():
        targets[str(row[0]).strip()] = {
            'key': str(row[1]).strip(),
            'name': str(row[2]).strip().upper()
        }
    logging.info(f"Database connected. Found {len(targets)} pending students.")
except Exception as e:
    sys.exit(f"[!] Database Connection Error: {e}")

if not targets:
    logging.info("No students found matching criteria. Exiting.")
    conn.close()
    sys.exit()

# -----------------------------------------------------------------------------
# BROWSER SETUP
# -----------------------------------------------------------------------------
chrome_options = Options()
chrome_options.binary_location = CHROME_BINARY_PATH
chrome_options.add_argument("--start-maximized")
chrome_options.add_argument("--no-sandbox")
chrome_options.add_argument("--disable-dev-shm-usage")

service = Service(CHROME_DRIVER_PATH)
driver = webdriver.Chrome(service=service, options=chrome_options)
wait = WebDriverWait(driver, 15)

# -----------------------------------------------------------------------------
# MAIN PROCESS
# -----------------------------------------------------------------------------
try:
    # 1. Login
    driver.get("https://placement.education.go.ke/login")
    wait.until(EC.element_to_be_clickable((By.ID, "username"))).send_keys(USERNAME)
    wait.until(EC.element_to_be_clickable((By.ID, "password"))).send_keys(PASSWORD)
    driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()

    # 2. OTP Handling
    otp_header = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "h4.MuiTypography-root")))
    otp_code = "".join(re.findall(r'\d+', otp_header.text))
    otp_inputs = driver.find_elements(By.CSS_SELECTOR, "input[autocomplete='one-time-code']")
    for i, char in enumerate(otp_code):
        if i < len(otp_inputs): otp_inputs[i].send_keys(char)
    driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()

    # 3. Navigation
    wait.until(EC.url_changes("https://placement.education.go.ke/login"))
    driver.get("https://placement.education.go.ke/dashboard/senior-school/admissions")

    SEARCH_XPATH = "//input[@type='text' and contains(@class, 'MuiOutlinedInput-input')]"

    # 4. Main Admission Loop
    for acc_no, details in targets.items():
        db_name = " ".join(details['name'].split()).upper()
        db_key = details['key']
        search_term = acc_no[:-3]

        logging.info(f"Processing: {db_name} ({acc_no})")

        try:
            # Clear and search
            search_box = wait.until(EC.element_to_be_clickable((By.XPATH, SEARCH_XPATH)))
            search_box.click()
            search_box.send_keys(Keys.CONTROL + "a")
            search_box.send_keys(Keys.BACKSPACE)
            search_box.send_keys(search_term)

            # Wait for MUI table to refresh
            time.sleep(2.0)

            rows = driver.find_elements(By.CLASS_NAME, "MuiDataGrid-row")
            found_match = False

            for row in rows:
                try:
                    web_id = row.find_element(By.CSS_SELECTOR, "div[data-field='assessment_number']").text.strip()
                    web_name_raw = row.find_element(By.CSS_SELECTOR, "div[data-field='student_name']").text
                    web_name = " ".join(web_name_raw.split()).upper()

                    # Logical match check
                    if web_id.startswith(search_term) and (db_name in web_name or web_name in db_name):
                        logging.info(f"   Match Found: {web_name}")

                        admit_btn = row.find_element(By.CSS_SELECTOR, "div[data-field='admit'] button")
                        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", admit_btn)
                        time.sleep(0.5)  # Allow scroll to settle
                        admit_btn.click()

                        # --- FIX START: ROBUST MODAL HANDLING ---

                        # A. Fill Modal Input
                        key_input = WebDriverWait(driver, 7).until(
                            EC.element_to_be_clickable((By.NAME, "admission_key")))
                        key_input.clear()
                        key_input.send_keys(db_key)

                        # B. Trigger Validation: Press TAB to force React to enable the button
                        time.sleep(0.5)

                        # C. Wait for Button to be Clickable (Not Disabled)
                        submit_btn = WebDriverWait(driver, 5).until(
                            EC.element_to_be_clickable((By.XPATH, "//button[@type='submit' and contains(., 'ADMIT')]"))
                        )

                        # D. Force Click via JavaScript (Bypasses 'click intercepted' errors)
                        driver.execute_script("arguments[0].click();", submit_btn)

                        # --- FIX END ---

                        # Wait for closure
                        wait.until(EC.invisibility_of_element_located((By.CLASS_NAME, "MuiDialog-root")))

                        # Database Sync
                        cursor.execute("UPDATE students SET commited = 1 WHERE assessment_no = %s", (acc_no,))
                        if not DB_CONFIG['autocommit']: conn.commit()

                        logging.info(f"   SUCCESS: {acc_no} marked as commited.")
                        found_match = True
                        time.sleep(1.0)
                        break

                except StaleElementReferenceException:
                    break  # Re-run search if DOM shifted

            if not found_match:
                logging.warning(f"   No portal match found for {db_name} with prefix {search_term}")

        except Exception as e:
            logging.error(f"   Failed to process {acc_no}: {e}")
            webdriver.ActionChains(driver).send_keys(Keys.ESCAPE).perform()

except Exception as e:
    logging.critical(f"Script aborted due to critical error: {e}")
finally:
    if 'conn' in locals(): conn.close()
    driver.quit()
    logging.info("Execution Finished.")