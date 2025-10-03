import asyncio
import csv
import json
import logging
import os
import random
import re
import signal
import sys
from datetime import datetime, timedelta
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError
from dotenv import load_dotenv

load_dotenv()

# Configure clean logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('instagram_scraper.log', encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Suppress warnings
logging.getLogger().setLevel(logging.INFO)

with open('config.json', 'r') as f:
    CONFIG = json.load(f)


class InstagramScraper:
    def __init__(self):
        self.config = CONFIG
        self.user_data_dir = os.path.join(os.getcwd(), self.config['user_data_dir'])
        os.makedirs(self.user_data_dir, exist_ok=True)
        self.username = os.getenv('INSTAGRAM_USERNAME')
        self.password = os.getenv('INSTAGRAM_PASSWORD')
        self.proxy_server = os.getenv('PROXY_SERVER')
        self.headless = os.getenv('HEADLESS', 'true').lower() == 'true'
        self.user_agents = [
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Safari/605.1.15",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/115.0",
        ]
        self.progress_file = 'scraper_progress.json'
        self.load_progress()
        self.shutdown = False
        self.max_profiles = self.config['max_profiles']
        self.total_profiles = 0
        self.current_hashtag = None
        self.profiles_per_hashtag = 0

    def load_progress(self):
        try:
            if os.path.exists(self.progress_file):
                with open(self.progress_file, 'r') as f:
                    self.progress = json.load(f)
            else:
                self.progress = {'processed_hashtags': [], 'csv_file': None}
        except Exception as e:
            logger.error(f"Error loading progress: {e}")
            self.progress = {'processed_hashtags': [], 'csv_file': None}

    def save_progress(self):
        try:
            with open(self.progress_file, 'w') as f:
                json.dump(self.progress, f, indent=2)
        except Exception as e:
            logger.error(f"Error saving progress: {e}")

    def load_existing_usernames(self, csv_filename):
        existing_usernames = set()
        if os.path.exists(csv_filename):
            try:
                with open(csv_filename, mode='r', encoding='utf-8') as file:
                    reader = csv.DictReader(file)
                    for row in reader:
                        if row.get('username'):
                            existing_usernames.add(row['username'])
            except Exception as e:
                logger.error(f"Error reading existing CSV {csv_filename}: {e}")
        logger.info(f"✓ Loaded {len(existing_usernames)} existing profiles from CSV")
        return existing_usernames

    def setup_shutdown_handler(self, browser):
        def signal_handler(sig, frame):
            logger.info("🛑 Shutdown signal received - saving progress...")
            self.shutdown = True
            self.save_progress()
            logger.info("✓ Progress saved successfully")

            async def close_browser():
                try:
                    await asyncio.wait_for(browser.close(), timeout=10.0)
                    logger.info("✓ Browser closed successfully")
                except Exception as e:
                    logger.error(f"Error closing browser: {e}")

            try:
                loop = asyncio.get_event_loop()
                loop.create_task(close_browser())
            except Exception as e:
                logger.error(f"Error scheduling close_browser task: {e}")
            logger.info("🔄 Exiting gracefully...")
            sys.exit(0)

        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)

    async def random_delay(self, min_delay=None, max_delay=None):
        delay_range = (min_delay, max_delay) if min_delay is not None and max_delay is not None else self.config[
            'delay_between_actions']
        delay = random.uniform(*delay_range)
        await asyncio.sleep(delay)

    async def is_logged_in(self, page):
        try:
            logged_in_selectors = [
                'nav[role="navigation"]',
                'svg[aria-label="Home"]',
                'svg[aria-label="Explore"]',
                'a[href="/direct/inbox/"]'
            ]
            for selector in logged_in_selectors:
                element = await page.query_selector(selector)
                if element and await element.is_visible():
                    return True
            login_form_selectors = [
                'input[name="username"]',
                'input[name="password"]',
                'button:has-text("Log in")'
            ]
            for selector in login_form_selectors:
                element = await page.query_selector(selector)
                if element and await element.is_visible():
                    return False
            return False
        except Exception as e:
            logger.error(f"Error checking login status: {e}")
            return False

    async def handle_login(self, page):
        try:
            if await self.is_logged_in(page):
                logger.info("✓ Already logged in")
                return True

            logger.info("🔐 Attempting login...")
            for attempt in range(3):
                try:
                    await page.goto("https://www.instagram.com/accounts/login/", timeout=60000)
                    await page.wait_for_selector('input[name="username"]', timeout=30000)
                    break
                except Exception as e:
                    if attempt == 2:
                        logger.error(f"❌ Failed to load login page after 3 attempts: {e}")
                        return False
                    await self.random_delay(5, 10)

            if not self.username or not self.password:
                logger.error("❌ Instagram credentials not found in .env")
                return False

            await page.locator('input[name="username"]').fill(self.username)
            await self.random_delay(1, 2)
            await page.locator('input[name="password"]').fill(self.password)
            await self.random_delay(1, 2)
            await page.locator('button[type="submit"]').click()
            await self.random_delay(3, 5)

            try:
                await page.wait_for_selector('nav[role="navigation"], div[role="dialog"]', timeout=30000)
            except:
                if await page.query_selector('xpath=//*[contains(text(), "Suspicious Login Attempt")]'):
                    logger.error("❌ Suspicious login attempt detected")
                    return False
                if await page.query_selector('xpath=//*[contains(text(), "Verify Your Account")]'):
                    logger.error("❌ Account verification required")
                    return False

            # Handle dismissal dialogs silently
            dismiss_selectors = [
                'button >> text=Not now',
                'button >> text=Save info',
                'button >> text=Later'
            ]
            for selector in dismiss_selectors:
                try:
                    button = await page.wait_for_selector(selector, timeout=5000)
                    if button and await button.is_visible():
                        await button.click()
                        await self.random_delay(2, 4)
                except:
                    continue

            if await self.is_logged_in(page):
                logger.info("✅ Login successful")
                return True

            logger.error("❌ Login failed")
            return False

        except Exception as e:
            logger.error(f"❌ Login failed: {e}")
            return False

    async def check_for_block(self, page):
        block_indicators = [
            'text="Log in to continue"',
            'button:has-text("Log In")',
            'text="Suspicious activity"',
            'iframe[src*="captcha"]',
            'text="Try Again Later"',
            'text="Please wait a few minutes"',
            'text="Something went wrong"'
        ]
        for selector in block_indicators:
            if await page.query_selector(selector):
                logger.error(f"🚫 Instagram block detected")
                return True
        return False

    async def check_post_date_from_post_page(self, page):
        timestamp_selectors = [
            'time[datetime]',
            'a time[datetime]',
            'span time[datetime]',
            'div._a9zs time[datetime]'
        ]
        for retry in range(5):
            try:
                await page.wait_for_selector('article[role="presentation"]', timeout=15000)
                for selector in timestamp_selectors:
                    element = await page.query_selector(selector)
                    if element:
                        timestamp = await element.get_attribute('datetime')
                        if timestamp:
                            post_datetime = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                            is_recent = post_datetime > datetime.now(post_datetime.tzinfo) - timedelta(days=90)
                            return is_recent, timestamp
                await self.random_delay(1, 2)
            except Exception as e:
                if retry == 4:  # Only log on final retry
                    logger.error(f"❌ Failed to retrieve post date after 5 attempts")
                await self.random_delay(1, 2)
        return False, 'N/A'

    async def navigate_to_profile(self, page, username):
        for attempt in range(3):
            try:
                profile_url = f"https://www.instagram.com/{username}/"
                await page.goto(profile_url, wait_until="domcontentloaded", timeout=30000)
                await page.wait_for_timeout(5000)
                header = await page.query_selector('header[class*="xrvj5dj"]')
                if header:
                    return True
                raise Exception("Profile page header not found")
            except Exception as e:
                if attempt == 2:  # Only log on final attempt
                    logger.error(f"❌ Failed to navigate to profile: {username}")
                    return False
                await self.random_delay()
        return False

    async def extract_profile_data(self, page, username):
        for attempt in range(3):
            try:
                await page.wait_for_timeout(2000)
                header = await page.query_selector('header')
                if not header:
                    raise Exception("Profile header not found")

                async def get_text(selector, context=header, default='N/A'):
                    try:
                        element = await context.query_selector(selector)
                        if element:
                            text = (await element.inner_text()).strip()
                            return text if text else default
                        return default
                    except:
                        return default

                async def get_attr(selector, attr, context=header, default='N/A'):
                    element = await context.query_selector(selector)
                    return await element.get_attribute(attr) if element else default

                def normalize_number(text):
                    if not text or text == 'N/A':
                        return 0
                    for suffix in ['followers', 'following', 'posts', 'follower', 'post']:
                        text = text.replace(suffix, '')
                    text = text.replace(',', '').replace(' ', '').strip()
                    match = re.match(r'([\d,.kKmM]+)\s*', text.lower())
                    if not match:
                        return 0
                    num = match.group(1).strip()
                    try:
                        if 'k' in num.lower():
                            return int(float(num.lower().replace('k', '')) * 1000)
                        elif 'm' in num.lower():
                            return int(float(num.lower().replace('m', '')) * 1000000)
                        return int(float(num))
                    except (ValueError, TypeError):
                        return 0

                name_selectors = [
                    'span.x1lliihq',
                    'h2.x1lliihq',
                    'div.x9f619 > span.x1lliihq',
                    'h1.x1lliihq',
                    'section.xc3tme8.x1xdureb.x18wylqe.x1vnunu7 span.x1lliihq',
                    'span._aacl._aaco._aacw._aacx._aad6'
                ]
                name = 'N/A'
                for selector in name_selectors:
                    name_text = await get_text(selector, context=page)
                    if name_text != 'N/A' and name_text != username:
                        name = name_text
                        break

                stats = {'posts': 'N/A', 'followers': 'N/A', 'following': 'N/A'}
                stat_selectors = [
                    ('posts', 'ul li:nth-child(1) span, ul li:nth-child(1) a span'),
                    ('followers', 'ul li:nth-child(2) span, ul li:nth-child(2) a span'),
                    ('following', 'ul li:nth-child(3) span, ul li:nth-child(3) a span')
                ]
                for key, selector in stat_selectors:
                    text = await get_text(selector, context=header)
                    stats[key] = normalize_number(text)

                follower_count = stats['followers']
                if not (2500 <= follower_count <= 50000):
                    logger.info(f"⏭️  Skipping @{username} - {follower_count:,} followers (outside target range)")
                    return None

                bio = await get_text('span._ap3a', context=page)
                bio = bio.replace('\n', ' | ') if bio != 'N/A' else ''
                profile_pic = await get_attr('img', 'src')
                profile_pic = profile_pic.split('?')[0] if profile_pic != 'N/A' else 'N/A'
                verified = 'yes' if await header.query_selector('svg[aria-label="Verified"]') else 'no'

                profile_data = {
                    'name': name,
                    'username': username,
                    'posts': stats['posts'],
                    'followers': stats['followers'],
                    'following': stats['following'],
                    'bio': bio,
                    'profile_pic': profile_pic,
                    'verified': verified,
                    'instagram_link': f"https://www.instagram.com/{username}/"
                }
                return profile_data
            except Exception as e:
                if attempt == 2:  # Only log on final attempt
                    logger.error(f"❌ Failed to extract profile data for @{username}")
                    return None
                await self.random_delay()
        return None

    async def wait_for_posts(self, page, selector='a[href^="/p/"], article', timeout=45000):
        try:
            await page.wait_for_selector(selector, state="visible", timeout=timeout)
            posts = await page.query_selector_all(selector)
            valid_posts = [post for post in posts if await post.is_visible() and await post.is_enabled()]
            return valid_posts
        except Exception as e:
            logger.error(f"❌ Error waiting for posts: {e}")
            return []

    async def process_post(self, page, post, writer, csv_file, existing_usernames):
        original_url = page.url
        post_url = None
        try:
            if not await post.is_visible():
                return None

            post_url = await post.get_attribute('href')
            if not post_url or not post_url.startswith('/p/'):
                return None

            post_url = f"https://www.instagram.com{post_url}"

            await post.scroll_into_view_if_needed()
            await post.click()
            await page.wait_for_selector('article[role="presentation"]', timeout=15000)
            await self.random_delay()

            is_recent, last_post_date = await self.check_post_date_from_post_page(page)
            if not is_recent:
                logger.info(f"📅 Skipping old post")
                await self.close_post(page)
                return None

            username_selectors = [
                'header a[href^="/"]:not([href*="/p/"])',
                'div._aacl._aaco._aacu._aacx._aad7._aade a[href^="/"]:not([href*="/p/"])'
            ]
            username = None
            for selector in username_selectors:
                try:
                    username_element = await page.wait_for_selector(selector, timeout=5000)
                    if username_element:
                        href = await username_element.get_attribute('href')
                        if href and href.startswith('/') and '/p/' not in href:
                            username = href.strip('/')
                            break
                except:
                    continue

            if not username:
                await self.close_post(page)
                return None

            logger.info(f"👤 Analyzing @{username}")
            profile_data = None
            if await self.navigate_to_profile(page, username):
                profile_data = await self.extract_profile_data(page, username)
                if profile_data:
                    profile_data['post_url'] = post_url
                    profile_data['last_post_date'] = last_post_date

                    if profile_data['username'] not in existing_usernames:
                        writer.writerow(profile_data)
                        csv_file.flush()
                        existing_usernames.add(profile_data['username'])
                        self.total_profiles += 1
                        self.profiles_per_hashtag += 1
                        logger.info(
                            f"✅ Saved @{profile_data['username']} ({profile_data['followers']:,} followers) - Total: {self.total_profiles}")

            await page.goto(original_url, wait_until="domcontentloaded", timeout=60000)
            await self.wait_for_posts(page, timeout=45000)
            return profile_data
        except Exception as e:
            logger.error(f"❌ Error processing post: {str(e)[:100]}")
            await self.close_post(page)
            return None

    async def close_post(self, page):
        try:
            close_selectors = [
                'button[aria-label="Close"]',
                'svg[aria-label="Close"]',
                'div[role="dialog"] button'
            ]
            for selector in close_selectors:
                close_button = await page.query_selector(selector)
                if close_button and await close_button.is_visible():
                    await close_button.click()
                    await self.random_delay()
                    return
            await page.keyboard.press("Escape")
            await self.random_delay()
        except Exception as e:
            pass  # Silently handle close errors

    async def scrape_hashtag(self, page, hashtag, writer, csv_file, existing_usernames):
        try:
            if hashtag in self.progress['processed_hashtags']:
                logger.info(f"⏭️  Skipping completed hashtag: #{hashtag}")
                return []

            self.current_hashtag = hashtag
            self.profiles_per_hashtag = 0
            logger.info(f"🏷️  Starting hashtag: #{hashtag}")

            hashtag_url = f'https://www.instagram.com/explore/tags/{hashtag}/'
            await page.goto(hashtag_url, wait_until="domcontentloaded", timeout=60000)

            posts = await self.wait_for_posts(page, timeout=60000)
            if not posts:
                logger.error(f"❌ No posts found for #{hashtag}")
                return []

            if await self.check_for_block(page):
                logger.error(f"🚫 Blocked from scraping #{hashtag}")
                return []

            profiles = []
            processed_urls = set()
            processed_usernames = set()
            scroll_attempts = 0
            max_scroll_attempts = 50

            while (len(profiles) < self.config['max_posts_per_hashtag'] and
                   scroll_attempts < max_scroll_attempts and
                   self.total_profiles < self.max_profiles):

                if self.shutdown:
                    logger.info(f"🛑 Shutdown detected - stopping #{hashtag}")
                    break

                posts = await self.wait_for_posts(page, timeout=30000)
                if not posts:
                    break

                logger.info(f"📄 Processing {len(posts)} posts (scroll {scroll_attempts + 1}/{max_scroll_attempts})")

                for i in range(len(posts)):
                    if (len(profiles) >= self.config['max_posts_per_hashtag'] or
                            self.total_profiles >= self.max_profiles):
                        break

                    posts = await self.wait_for_posts(page, timeout=30000)
                    if i >= len(posts):
                        break
                    post = posts[i]

                    href = await post.get_attribute('href')
                    if not href or href in processed_urls:
                        continue
                    processed_urls.add(href)

                    profile_data = await self.process_post(page, post, writer, csv_file, existing_usernames)
                    if profile_data and profile_data['username'] not in processed_usernames:
                        profiles.append(profile_data)
                        processed_usernames.add(profile_data['username'])
                    await self.random_delay()

                if (len(profiles) < self.config['max_posts_per_hashtag'] and
                        self.total_profiles < self.max_profiles):
                    scroll_attempts += 1
                    await page.mouse.wheel(0, 1000)
                    await self.random_delay(1, 3)

            if profiles or scroll_attempts >= max_scroll_attempts:
                self.progress['processed_hashtags'].append(hashtag)
                self.save_progress()

            logger.info(f"✅ Completed #{hashtag}: {self.profiles_per_hashtag} new profiles found")
            return profiles

        except Exception as e:
            logger.error(f"❌ Error scraping #{hashtag}: {e}")
            return []

    async def run(self):
        logger.info("🚀 Starting Instagram Profile Scraper")

        async with async_playwright() as p:
            browser_args = [
                '--disable-blink-features=AutomationControlled',
                '--no-sandbox',
                '--disable-dev-shm-usage',
                '--disable-web-security',
                '--disable-features=IsolateOrigins,site-per-process'
            ]
            if self.proxy_server:
                browser_args.append(f'--proxy-server={self.proxy_server}')

            browser = await p.chromium.launch_persistent_context(
                self.user_data_dir,
                headless=self.headless,
                viewport=self.config['viewport'],
                locale='en-US',
                timezone_id=self.config['timezone_id'],
                user_agent=random.choice(self.user_agents),
                args=browser_args,
                ignore_https_errors=True
            )

            self.setup_shutdown_handler(browser)

            page = await browser.new_page()
            await page.add_init_script("""
                Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
                window.navigator.chrome = { runtime: {} };
                Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
                Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
            """)

            await page.context.grant_permissions(['geolocation'])
            await page.evaluate("""{
                navigator.geolocation.getCurrentPosition = (success, error, options) => {
                    if (typeof success === 'function') {
                        success({
                            coords: {
                                latitude: 48.8566,
                                longitude: 2.3522,
                                accuracy: 1000
                            },
                            timestamp: Date.now()
                        });
                    } else if (typeof error === 'function') {
                        error(new Error('Geolocation success callback is not a function'));
                    }
                };
            }""")

            logger.info("🌐 Navigating to Instagram...")
            await page.goto("https://www.instagram.com/", timeout=120000)

            if not await self.handle_login(page):
                logger.error("❌ Login failed - exiting")
                await browser.close()
                return

            csv_filename = self.progress.get('csv_file')
            if not csv_filename or not os.path.exists(csv_filename):
                timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                csv_filename = f'instagram_profiles_{timestamp}.csv'
                self.progress['csv_file'] = csv_filename
                self.save_progress()
                logger.info(f"📁 Created new CSV file: {csv_filename}")

            existing_usernames = self.load_existing_usernames(csv_filename)
            self.total_profiles = len(existing_usernames)

            logger.info(f"🎯 Target: {self.max_profiles} profiles | Current: {self.total_profiles}")
            logger.info(f"📋 Hashtags to process: {', '.join(['#' + h for h in self.config['hashtags']])}")

            with open(csv_filename, mode='a', newline='', encoding='utf-8') as file:
                writer = csv.DictWriter(file, fieldnames=[
                    'name', 'username', 'posts', 'followers', 'following', 'bio',
                    'last_post_date', 'profile_pic', 'verified', 'instagram_link', 'post_url'
                ])
                if file.tell() == 0:
                    writer.writeheader()

                for hashtag in self.config['hashtags']:
                    if self.shutdown or self.total_profiles >= self.max_profiles:
                        break
                    await self.scrape_hashtag(page, hashtag, writer, file, existing_usernames)
                    await self.random_delay(10, 20)

            logger.info(f"🎉 Scraping completed successfully!")
            logger.info(f"📊 Total profiles collected: {self.total_profiles}")
            logger.info(f"💾 Results saved to: {csv_filename}")
            await browser.close()


if __name__ == '__main__':
    scraper = InstagramScraper()
    asyncio.run(scraper.run())