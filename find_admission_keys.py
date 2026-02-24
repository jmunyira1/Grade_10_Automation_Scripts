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
import time
import os
import re
import glob
import pdfplumber
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException
from rapidfuzz import process, fuzz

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
DOWNLOAD_DIR = os.path.join(os.getcwd(), "temp_letters")
if not os.path.exists(DOWNLOAD_DIR):
    os.makedirs(DOWNLOAD_DIR)


# --- DATABASE FUNCTIONS ---
try:
    import mariadb as db_driver
except ImportError:
    import pymysql as db_driver


def get_pending_students():
    conn = db_driver.connect(**DB_CONFIG)
    cursor = conn.cursor()
    query = """
            SELECT s.assessment_no, c.code AS centre_code, s.name
            FROM students s
                     INNER JOIN centre_codes c ON s.centre_id = c.id
            WHERE s.admitted = 1 AND s.admission_key IS NULL \
               OR s.admission_key = ''; \
            """
    cursor.execute(query)
    records = cursor.fetchall()
    conn.close()
    return records


def update_db(assessment_no, adm_key, corrected_name, is_placed_here):
    """
    Updates Admission Key, Name, and the 'placedhere' flag.
    """
    try:
        conn = mysql.connector.connect(**DB_CONFIG)
        cursor = conn.cursor()

        # Convert boolean to 1 or 0 for the database
        placed_val = 1 if is_placed_here else 0

        # UPDATED QUERY: Includes 'placedhere'
        query = """
                UPDATE students
                SET admission_key = %s, \
                    name          = %s, \
                    placedhere    = %s
                WHERE assessment_no = %s \
                """
        cursor.execute(query, (adm_key, corrected_name, placed_val, assessment_no))

        conn.commit()
        print(f"   [✓] DB Updated: Key='{adm_key}', Name='{corrected_name}', PlacedHere={placed_val}")

    except mysql.connector.Error as err:
        print(f"   [!] DB Error: {err}")
    finally:
        if conn.is_connected():
            cursor.close()
            conn.close()


# --- UTILITY FUNCTIONS ---

def clean_download_dir():
    files = glob.glob(os.path.join(DOWNLOAD_DIR, "*"))
    for f in files:
        try:
            os.remove(f)
        except OSError:
            pass


def wait_for_download(timeout=30):
    end_time = time.time() + timeout
    while time.time() < end_time:
        files = glob.glob(os.path.join(DOWNLOAD_DIR, "*.pdf"))
        # Ensure it's not a temporary download file (.crdownload)
        if files and not glob.glob(os.path.join(DOWNLOAD_DIR, "*.crdownload")):
            return files[0]
        time.sleep(0.5)
    return None


def extract_data_from_pdf(path):
    """
    Returns: (Admission Key, Full Name from PDF, Boolean is_placed_here)
    """
    try:
        with pdfplumber.open(path) as pdf:
            # --- CHECK FIRST PAGE FOR SCHOOL NAME ---
            first_page_text = ""
            if len(pdf.pages) > 0:
                first_page_text = pdf.pages[0].extract_text() or ""

            # Check for the specific text (Case insensitive check)
            is_placed_here = "KISERIAN MIXED DAY" in first_page_text.upper()

            # --- EXTRACT TEXT FROM FIRST FEW PAGES FOR DETAILS ---
            text = ""
            for i, page in enumerate(pdf.pages):
                if i > 1: break
                text += page.extract_text() or ""

            # 1. Get Key
            key_match = re.search(r"ADMISSION CODE:\s*(\w+)", text, re.IGNORECASE)
            adm_key = key_match.group(1) if key_match else None

            # 2. Get Name (Next 3 words after 'NAME:')
            name_match = re.search(r"NAME[:\s]+(.*?)(?:\n|$)", text, re.IGNORECASE)

            pdf_name_extracted = None
            if name_match:
                raw_name_string = name_match.group(1)
                words = raw_name_string.split()
                # Take first 3 words
                pdf_name_extracted = " ".join(words[:3])

            return adm_key, pdf_name_extracted, is_placed_here

    except Exception as e:
        print(f"   [!] PDF Read Error: {e}")
        return None, None, False


def verify_name_flexible(db_name, pdf_name_extracted, threshold=75, min_matches=1):
    """
    Matches DB name against PDF Name with flexible match count requirements.
    """
    if not db_name or not pdf_name_extracted:
        return False

    db_parts = [p.lower() for p in str(db_name).split() if len(p) > 1]
    pdf_parts = [p.lower() for p in str(pdf_name_extracted).split() if len(p) > 1]

    # LOGIC CHANGE: We use the passed parameter instead of hardcoding logic
    # However, we ensure we don't require more matches than parts exist
    required = min(min_matches, len(db_parts))

    matches = 0
    matched_log = []

    # We copy the pdf_parts list so we can remove used words to prevent
    # one PDF word matching multiple DB words (optional but recommended)
    pdf_pool = pdf_parts.copy()

    for db_part in db_parts:
        # Only process if we still have words in the PDF pool
        if not pdf_pool:
            matched_log.append(f"{db_part}->[NO_WORDS_LEFT]")
            continue

        result = process.extractOne(db_part, pdf_pool, scorer=fuzz.ratio)

        if result:
            match_word, score, index = result  # extractOne returns tuple

            # Stricter threshold for very short names (e.g., 'Li', 'Al')
            curr_threshold = 85 if len(db_part) <= 3 else threshold

            if score >= curr_threshold:
                matches += 1
                matched_log.append(f"{db_part}->{match_word}({int(score)}%)")
                # Remove matched word so it can't be reused for another name part
                pdf_pool.pop(index)
            else:
                matched_log.append(f"{db_part}->{match_word}[FAIL:{int(score)}%]")

    print(f"   [?] Match Details: {matched_log}")

    # Success if matches meet the requirement
    return matches >= required


# --- MAIN EXECUTION ---

chrome_options = Options()
chrome_options.add_argument("--no-sandbox")
chrome_options.add_argument("--disable-dev-shm-usage")
# chrome_options.add_argument("--headless")

prefs = {
    "download.default_directory": DOWNLOAD_DIR,
    "download.prompt_for_download": False,
    "plugins.always_open_pdf_externally": True
}
chrome_options.add_experimental_option("prefs", prefs)

service = Service("/usr/bin/chromedriver")
driver = webdriver.Chrome(service=service, options=chrome_options)
wait = WebDriverWait(driver, 10)

try:
    students = get_pending_students()
    print(f"[*] Found {len(students)} pending records.")

    driver.get("https://placement.education.go.ke/admission-letter")

    for assessment_no, centre_code, student_name in students:
        if not str(centre_code).isdigit(): continue

        print(f"\n[>] Processing: {assessment_no} | DB Name: {student_name}")
        clean_download_dir()

        try:
            # 1. Fill Form
            wait.until(EC.presence_of_element_located((By.ID, "assessment_number"))).clear()
            driver.find_element(By.ID, "assessment_number").send_keys(assessment_no)

            cen_input = driver.find_element(By.ID, "kenc_code")
            cen_input.clear()
            cen_input.send_keys(str(centre_code))

            driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()

            # 2. Download
            try:
                wait.until(EC.element_to_be_clickable((By.XPATH, "//button[contains(., 'Download Letter')]"))).click()
            except TimeoutException:
                print(f"   [!] Student not found.")
                driver.refresh()
                continue

            # 3. Process
            pdf_path = wait_for_download(15)
            if pdf_path:
                # UNPACK ALL 3 VALUES HERE
                adm_key, pdf_name, is_placed_here = extract_data_from_pdf(pdf_path)

                if adm_key and pdf_name:
                    # 4. Verify & Update
                    if verify_name_flexible(student_name, pdf_name):
                        clean_new_name = pdf_name.title()
                        print(f"   [+] MATCH! Updating DB. Placed Here? {is_placed_here}")

                        # PASS is_placed_here TO DB UPDATE
                        update_db(assessment_no, adm_key, clean_new_name, is_placed_here)
                    else:
                        print(f"   [X] MISMATCH. DB: '{student_name}' != PDF: '{pdf_name}'")
                else:
                    print(f"   [!] Data extraction failed (Key or Name missing).")
            else:
                print(f"   [!] Download failed.")

            driver.refresh()

        except Exception as e:
            print(f"   [!] Error: {e}")
            driver.refresh()
            continue

finally:
    driver.quit()