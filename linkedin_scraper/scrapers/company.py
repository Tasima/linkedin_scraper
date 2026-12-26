"""
Company scraper for LinkedIn.

Extracts company information from LinkedIn company pages.
"""
import asyncio
import logging
import re
from typing import Dict, List, Optional, Tuple

from lxml import html as lxml_html
from playwright.async_api import Page

from ..models.business import CANONICAL_COMPANY_URL, company_slug
from ..models.company import Company, CompanySummary, Employee
from ..core.exceptions import AuthenticationError, ProfileNotFoundError, RateLimitError
from ..callbacks import ProgressCallback, SilentCallback
from .base import BaseScraper
from .company_search import _FOLLOWERS_RE, _chunks, _norm

logger = logging.getLogger(__name__)

# --- pure HTML parsers (unit-tested against fixtures, no browser) -------------
#
# They key on link shapes (/in/, /company/, /showcase/) and visible heading
# text. LinkedIn's design-system classes (artdeco-entity-lockup__title /
# __subtitle) are used where present, with a text fallback.

_NUMBER = r"(\d[\d,.]*\s*[KkMm]?)"
_ASSOCIATED_RE = re.compile(_NUMBER + r"\s+associated members?\b", re.IGNORECASE)
_ALL_EMPLOYEES_RE = re.compile(
    r"\b(?:view|see) all " + _NUMBER + r"\s+employees\b", re.IGNORECASE
)
_PROFILE_HREF_RE = re.compile(r"linkedin\.com/in/([^/?#]+)|^/in/([^/?#]+)", re.IGNORECASE)
_RELATED_HREF_RE = re.compile(
    r"(?:linkedin\.com)?/(company|showcase)/([^/?#]+)", re.IGNORECASE
)
_RELATED_HEADINGS = {"affiliated pages", "showcase pages"}
_RESERVED_COMPANY_SLUGS = {"setup", "admin", "unavailable"}
_DEGREE_RE = re.compile(r"^[·•]?\s*(?:1st|2nd|3rd\+?)$", re.IGNORECASE)
_CARD_ACTIONS = {"message", "connect", "follow", "following", "pending", "view profile"}
_HIDDEN_MEMBER = "linkedin member"
PROFILE_URL = "https://www.linkedin.com/in/{slug}/"
RELATED_URL = "https://www.linkedin.com/{kind}/{slug}/"


def _visible_root(html_text: str):
    """Parse HTML and drop script/style/code blobs (LinkedIn embeds JSON in <code>)."""
    if not html_text or not html_text.strip():
        return None
    try:
        doc = lxml_html.fromstring(html_text)
    except Exception:
        return None
    for bad in doc.xpath("//script | //style | //code | //template"):
        bad.drop_tree()
    return doc


def _to_int(raw: str) -> Optional[int]:
    raw = raw.replace(" ", "").replace(",", "")
    scale = 1
    if raw[-1:].lower() == "k":
        scale, raw = 1_000, raw[:-1]
    elif raw[-1:].lower() == "m":
        scale, raw = 1_000_000, raw[:-1]
    try:
        return int(round(float(raw) * scale))
    except ValueError:
        return None


def parse_headcount(html_text: str) -> Optional[int]:
    """LinkedIn members who list the company: "N associated members".

    Falls back to the logged-out "View all N employees" link. The "10,001+
    employees" size range is never used: it is a bucket, not a count.
    """
    doc = _visible_root(html_text)
    if doc is None:
        return None
    text = _norm(doc.text_content())
    for pattern in (_ASSOCIATED_RE, _ALL_EMPLOYEES_RE):
        match = pattern.search(text)
        if match:
            return _to_int(match.group(1))
    return None


def _has_class(el, name: str) -> bool:
    return name in (el.get("class") or "").split()


def _closest(el, tag: str):
    for ancestor in el.iterancestors():
        if ancestor.tag == tag:
            return ancestor
    return None


def _section_under(heading, own_title: str):
    """Smallest ancestor of ``heading`` that holds list items.

    Gives up (None) once an ancestor also holds another section's heading
    (one not inside a card), so a neighbouring section is never swallowed.
    """
    for ancestor in heading.iterancestors():
        if ancestor.tag in ("main", "body", "html"):
            return None
        for other in ancestor.xpath(".//h2 | .//h3"):
            if other is heading or _closest(other, "li") is not None:
                continue
            if _norm(other.text_content()).lower() != own_title:
                return None
        if ancestor.xpath(".//li"):
            return ancestor
    return None


def _sections(doc, titles: set) -> List:
    found = []
    for heading in doc.xpath("//h2 | //h3"):
        title = _norm(heading.text_content()).lower()
        if title in titles and _closest(heading, "li") is None:
            section = _section_under(heading, title)
            if section is not None:
                found.append(section)
    return found


def parse_related_pages(html_text: str) -> Tuple[List[CompanySummary], List[CompanySummary]]:
    """Showcase pages and affiliated companies from the "Affiliated pages" rail.

    LinkedIn lists both kinds in one section; the link says which is which
    (/showcase/<slug> vs /company/<slug>). Followers is None unless the card
    shows a count (signed-in cards currently don't).
    """
    doc = _visible_root(html_text)
    if doc is None:
        return [], []
    showcase: List[CompanySummary] = []
    affiliated: List[CompanySummary] = []
    seen = set()
    for section in _sections(doc, _RELATED_HEADINGS):
        for anchor in section.xpath(".//a[@href]"):
            match = _RELATED_HREF_RE.search(anchor.get("href", ""))
            if not match:
                continue
            kind, slug = match.group(1).lower(), match.group(2)
            if kind == "company" and slug.lower() in _RESERVED_COMPANY_SLUGS:
                continue
            if (kind, slug) in seen:
                continue
            seen.add((kind, slug))
            card = _closest(anchor, "li")
            if card is None:  # lxml elements are falsy when childless: no `or`
                card = anchor
            chunks = [c for c in _chunks(card) if c.lower() not in _CARD_ACTIONS]
            followers = None
            for chunk in chunks:
                found = _FOLLOWERS_RE.search(chunk)
                if found:
                    followers = found.group(1).replace(" ", "")
                    break
            summary = CompanySummary(
                linkedin_url=RELATED_URL.format(kind=kind, slug=slug),
                name=chunks[0] if chunks else None,
                followers=followers,
            )
            (showcase if kind == "showcase" else affiliated).append(summary)
    return showcase, affiliated


def _profile_slug(href: str) -> Optional[str]:
    match = _PROFILE_HREF_RE.search(href or "")
    if not match:
        return None
    return (match.group(1) or match.group(2) or "").strip() or None


def _class_text(card, class_name: str) -> Optional[str]:
    for el in card.iter():
        if isinstance(el.tag, str) and _has_class(el, class_name):
            text = _norm(el.text_content())
            if text:
                return text
    return None


# Lines LinkedIn adds under a card, which are not the person's headline.
_CARD_NOTE_RE = re.compile(r"(?:\bmutual connections?$|^Based on your profile$)", re.IGNORECASE)


def _employee_card(anchor):
    """The card around a profile link: an <li>, or since late 2026 a role="listitem" div.

    The page's highlights and suggested companies are such divs too, and show a face with
    a profile link. They also link to a company page, which an employee's card doesn't.
    """
    found = anchor.xpath('ancestor::*[self::li or @role="listitem"][1]')
    if not found or (found[0].tag != "li" and found[0].xpath('.//a[contains(@href, "/company/")]')):
        return None
    return found[0]


def _employee_fields(card) -> Tuple[Optional[str], Optional[str]]:
    """(name, headline) from a People-tab card, read from DOM text (never clamped)."""
    name = _class_text(card, "artdeco-entity-lockup__title")
    headline = _class_text(card, "artdeco-entity-lockup__subtitle")
    if name and headline:
        return name, headline
    # Fallback when the design-system classes are gone: first chunk is the
    # name; the headline is the next chunk that isn't a degree badge or button.
    chunks = _chunks(card)
    if not name and chunks:
        name = chunks[0]
    if not headline:
        for chunk in chunks:
            if (chunk == name or _DEGREE_RE.match(chunk) or _CARD_NOTE_RE.search(chunk)
                    or chunk.lower() in _CARD_ACTIONS):
                continue
            headline = chunk
            break
    return name, headline


def parse_employees(html_text: str) -> List[Employee]:
    """Employee cards (name, headline, profile link), deduped, in page order.

    One card per list item holding a /in/<slug> link. Cards with no profile link
    or named "LinkedIn Member" (out of network) are dropped.
    """
    doc = _visible_root(html_text)
    if doc is None:
        return []
    employees: List[Employee] = []
    by_slug: Dict[str, int] = {}
    by_person: Dict[Tuple[str, Optional[str]], int] = {}
    done_cards = set()
    for anchor in doc.xpath("//a[@href]"):
        if not _profile_slug(anchor.get("href", "")):
            continue
        card = _employee_card(anchor)
        if card is None or card in done_cards:
            continue  # header face piles aren't cards; one employee per card
        done_cards.add(card)
        slug = _best_slug(card)
        name, headline = _employee_fields(card)
        if not slug or not name or name.lower() == _HIDDEN_MEMBER:
            continue
        if slug in by_slug:
            continue
        # The same member can appear under a vanity slug in one section and an
        # opaque member id (ACoA…) in another: keep one, with the vanity URL.
        person = (name, headline)
        if person in by_person:
            kept = employees[by_person[person]]
            if _is_member_id(_profile_slug(kept.linkedin_url)) and not _is_member_id(slug):
                kept.linkedin_url = PROFILE_URL.format(slug=slug)
                by_slug[slug] = by_person[person]
            continue
        by_slug[slug] = by_person[person] = len(employees)
        employees.append(
            Employee(
                name=name,
                designation=headline,
                linkedin_url=PROFILE_URL.format(slug=slug),
            )
        )
    return employees


def _is_member_id(slug: Optional[str]) -> bool:
    """LinkedIn's opaque member ids (ACoAA…) as opposed to vanity slugs."""
    return bool(slug) and slug.startswith("ACoA")


def _best_slug(card) -> Optional[str]:
    """The card's profile slug, preferring a vanity slug over a member id."""
    slugs = [
        s for s in (_profile_slug(a.get("href", "")) for a in card.xpath(".//a[@href]")) if s
    ]
    for slug in slugs:
        if not _is_member_id(slug):
            return slug
    return slugs[0] if slugs else None


_SHOW_MORE_SELECTOR = 'button:has-text("Show more results")'


# --- where a company URL ended up --------------------------------------------

COMPANY_OK = "ok"
COMPANY_MOVED = "moved"
COMPANY_DELETED = "deleted"

_DELETED_SLUGS = {"unavailable"}
_AUTH_PATH_MARKERS = ("/login", "/authwall", "/uas/login", "/checkpoint", "/signup")


def classify_company_url(requested_url: str, final_url: str) -> Tuple[str, Optional[str]]:
    """Classify where navigating to a company page ended up.

    Returns ``(status, canonical_final_url)``:

    - ``"ok"``: the same company slug (ignoring case and URL encoding)
    - ``"moved"``: a different company slug; the URL is its canonical page
    - ``"deleted"``: ``/company/unavailable/`` (LinkedIn's page for deleted
      companies) or any non-company page; the URL is None

    Login / authwall / checkpoint pages aren't classified: they mean the
    session failed, not that the company is gone, so they raise
    :class:`AuthenticationError`.
    """
    lowered = (final_url or "").lower()
    if any(marker in lowered for marker in _AUTH_PATH_MARKERS):
        raise AuthenticationError(
            f"LinkedIn sent {requested_url} to a login/checkpoint page; the session may have expired."
        )
    final_slug = company_slug(final_url)
    if not final_slug or final_slug.casefold() in _DELETED_SLUGS:
        return COMPANY_DELETED, None
    canonical = CANONICAL_COMPANY_URL.format(slug=final_slug)
    requested_slug = company_slug(requested_url) or ""
    if final_slug.casefold() == requested_slug.casefold():
        return COMPANY_OK, canonical
    return COMPANY_MOVED, canonical


class CompanyScraper(BaseScraper):
    """
    Scraper for LinkedIn company pages.
    
    Example:
        async with BrowserManager() as browser:
            scraper = CompanyScraper(browser.page)
            company = await scraper.scrape("https://www.linkedin.com/company/microsoft/")
            print(company.to_json())
    """
    
    def __init__(self, page: Page, callback: Optional[ProgressCallback] = None):
        """
        Initialize company scraper.
        
        Args:
            page: Playwright page object
            callback: Optional progress callback
        """
        super().__init__(page, callback or SilentCallback())
    
    async def scrape(
        self,
        linkedin_url: str,
        employee_limit: int = 0,
        employee_page_delay: float = 1.5,
    ) -> Company:
        """
        Scrape a LinkedIn company page.

        Args:
            linkedin_url: URL of the LinkedIn company page
            employee_limit: Employees to collect from the People tab (name,
                headline, profile link). 0 skips the People tab entirely.
            employee_page_delay: Pause between "Show more results" clicks

        Returns:
            Company object with scraped data
        """
        logger.info(f"Starting company scraping: {linkedin_url}")
        await self.callback.on_start("company", linkedin_url)
        
        # The About tab holds the overview fields (website, size, etc.).
        about_url = self._build_about_url(linkedin_url)
        await self.navigate_and_wait(about_url)
        await self.callback.on_progress("Navigated to company page", 10)
        
        # Check if page exists
        await self.check_rate_limit()
        status, final_url = classify_company_url(linkedin_url, self.page.url)
        if status == COMPANY_DELETED:
            raise ProfileNotFoundError(
                f"Company page not found: {linkedin_url} redirected to {self.page.url}"
            )
        if status == COMPANY_MOVED:
            logger.info(f"Company page moved: {linkedin_url} -> {final_url}")
            linkedin_url = final_url
        
        # Extract basic info
        name = await self._get_name()
        await self.callback.on_progress(f"Got company name: {name}", 20)
        
        about_us = await self._get_about()
        await self.callback.on_progress("Got about section", 30)
        
        # Extract overview details
        overview = await self._get_overview()
        await self.callback.on_progress("Got overview details", 50)

        # Headcount and the related-pages rail are on the About tab already
        # loaded; scroll so the lazily rendered side rail is in the DOM.
        headcount, showcase, affiliated = None, [], []
        try:
            await self.scroll_page_to_bottom(pause_time=1, max_scrolls=3)
            about_html = await self.page.content()
            headcount = parse_headcount(about_html)
            showcase, affiliated = parse_related_pages(about_html)
        except Exception as e:
            logger.warning(f"Error reading headcount/related pages: {e}")
        await self.callback.on_progress("Got headcount and related pages", 60)

        employees: List[Employee] = []
        if employee_limit > 0:
            employees = await self._get_employees(
                about_url, employee_limit, employee_page_delay
            )
            await self.callback.on_progress(f"Got {len(employees)} employees", 90)

        # Create company object
        company = Company(
            linkedin_url=linkedin_url,
            name=name,
            about_us=about_us,
            headcount=headcount,
            showcase_pages=showcase,
            affiliated_companies=affiliated,
            employees=employees,
            **overview
        )
        
        await self.callback.on_progress("Scraping complete", 100)
        await self.callback.on_complete("company", company)
        
        logger.info(f"Successfully scraped company: {name}")
        return company
    
    async def resolve(self, linkedin_url: str) -> Tuple[str, Optional[str]]:
        """Open a company page and report whether it exists, moved or was deleted.

        One page load, no scraping. Returns ``(status, canonical_final_url)``
        as :func:`classify_company_url` does.

        Raises:
            AuthenticationError: if LinkedIn sends the page to a login/checkpoint
            RateLimitError: if LinkedIn rate-limits the request
        """
        await self.navigate_and_wait(linkedin_url)
        return classify_company_url(linkedin_url, self.page.url)

    def _build_about_url(self, company_url: str) -> str:
        """Build the About tab URL for a company page."""
        base = company_url.rstrip("/")
        for suffix in ("/about", "/home", "/posts", "/jobs", "/life", "/people"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
                break
        return f"{base}/about/"

    async def _get_employees(
        self, about_url: str, limit: int, page_delay: float
    ) -> List[Employee]:
        """Collect up to ``limit`` employee cards from the People tab.

        Scrolls and clicks "Show more results" until the limit is reached or a
        pass adds nothing. Never fails the company scrape: a blocked or empty
        People tab gives [] with a warning.
        """
        people_url = about_url[: -len("about/")] + "people/"
        try:
            await self.navigate_and_wait(people_url)
            try:
                await self.page.wait_for_selector('a[href*="/in/"]', timeout=10000)
            except Exception:
                pass  # no cards rendered; the parse below decides

            employees: List[Employee] = []
            previous = -1
            max_passes = limit // 10 + 5  # LinkedIn adds ~12 cards per click
            for _ in range(max_passes):
                await self.scroll_page_to_bottom(pause_time=1, max_scrolls=2)
                employees = parse_employees(await self.page.content())
                if len(employees) >= limit or len(employees) == previous:
                    break
                previous = len(employees)
                button = self.page.locator(_SHOW_MORE_SELECTOR)
                if await button.count():
                    try:
                        await button.first.click(timeout=5000)
                    except Exception as e:
                        logger.debug(f"Could not click Show more results: {e}")
                await asyncio.sleep(page_delay)

            if not employees:
                logger.warning(
                    f"No employee cards found on {people_url} "
                    "(not signed in, no visible members, or changed markup)."
                )
            return employees[:limit]
        except RateLimitError:
            raise  # carrying on would only dig the rate limit deeper
        except Exception as e:
            logger.warning(f"Could not read employees from {people_url}: {e}")
            return []

    async def _get_name(self) -> str:
        """Extract company name."""
        try:
            name = await self.page.evaluate("""() => {
                const main = document.querySelector('main');
                const el = main ? main.querySelector('h1, h2') : null;
                return el ? el.innerText.trim() : null;
            }""")
            if name:
                return name
        except Exception as e:
            logger.warning(f"Error getting company name: {e}")

        try:
            # Try main heading
            name_elem = self.page.locator('h1').first
            name = await name_elem.inner_text()
            return name.strip()
        except Exception as e:
            logger.warning(f"Error getting company name: {e}")
            return "Unknown Company"

    async def _get_about(self) -> Optional[str]:
        """Extract about/description section."""
        try:
            about = await self.page.evaluate("""() => {
                const main = document.querySelector('main');
                if (!main) return null;

                let scope = main;
                const overview = [...main.querySelectorAll('h2')]
                    .find(h => h.innerText.trim() === 'Overview');
                if (overview) {
                    let el = overview;
                    for (let i = 0; i < 5 && el; i++) {
                        const longP = [...el.querySelectorAll('p')]
                            .find(p => p.innerText.trim().length > 120);
                        if (longP) { scope = el; break; }
                        el = el.parentElement;
                    }
                }

                let best = null;
                for (const p of scope.querySelectorAll('p')) {
                    const t = p.innerText.trim();
                    if (t.length > 120 && (!best || t.length > best.length)) {
                        best = t;
                    }
                }
                return best;
            }""")
            if about:
                return about.strip()
        except Exception as e:
            logger.debug(f"Error getting about section: {e}")

        # Fallback: legacy "About us" section
        try:
            sections = await self.page.locator('section').all()
            for section in sections:
                section_text = await section.inner_text()
                if 'About us' in section_text[:50]:
                    paragraphs = await section.locator('p').all()
                    if paragraphs:
                        about = await paragraphs[0].inner_text()
                        return about.strip()
        except Exception as e:
            logger.debug(f"Error getting about section: {e}")
        return None

    
    async def _get_overview(self) -> dict:
        """
        Extract company overview details (website, industry, size, etc.).
        
        Returns dict with: website, phone, headquarters, founded, industry,
        company_type, company_size, specialties
        """
        overview = {
            "website": None,
            "phone": None,
            "headquarters": None,
            "founded": None,
            "industry": None,
            "company_type": None,
            "company_size": None,
            "specialties": None
        }
        
        try:
            # Current LinkedIn About tab: label/value pairs rendered as <p>.
            data = await self.page.evaluate("""() => {
                const main = document.querySelector('main');
                if (!main) return {};
                const labels = {
                    'Website': 'website',
                    'Industry': 'industry',
                    'Company size': 'company_size',
                    'Headquarters': 'headquarters',
                    'Type': 'company_type',
                    'Founded': 'founded',
                    'Specialties': 'specialties',
                    'Phone': 'phone'
                };
                const out = {};
                for (const p of main.querySelectorAll('p')) {
                    const label = (p.innerText || '').trim();
                    const key = labels[label];
                    if (!key || out[key]) continue;
                    const row = p.parentElement ? p.parentElement.parentElement : null;
                    if (!row) continue;
                    const valueDiv = row.children[1];
                    if (!valueDiv) continue;
                    const value = (valueDiv.innerText || '').trim();
                    if (value) out[key] = value.split('\\n')[0].trim();
                }
                return out;
            }""")

            for key, value in (data or {}).items():
                if key in overview:
                    overview[key] = value

            # Try to find website link if the label parsing missed it
            # LinkedIn often puts website in the about section or as a link
            if not overview.get("website"):
                try:
                    links = await self.page.locator('main a').all()
                    for link in links:
                        href = await link.get_attribute('href')
                        if href and 'linkedin' not in href and ('http' in href or 'www.' in href):
                            link_text = await link.inner_text()
                            # Skip navigation links, look for actual website URLs
                            if link_text and any(word in link_text.lower() for word in ['learn more', 'website', 'visit']):
                                overview['website'] = href
                                break
                except Exception as e:
                    logger.debug(f"Error finding website: {e}")

            # dt/dd structure (the signed-in About tab: <dt><h3>Label</h3></dt>
            # <dd>value</dd>). Runs whenever a field is still missing, and only
            # fills missing ones: the website link above used to make this skip.
            if not all(overview.values()):
                dt_elements = await self.page.locator('dt').all()

                for dt in dt_elements:
                    label = await dt.inner_text()
                    label = label.strip().lower()

                    dd = dt.locator('xpath=following-sibling::dd[1]')
                    value = await dd.inner_text() if await dd.count() > 0 else None
                    if not value or not value.strip():
                        continue
                    # First line only: Company size's dd is followed by an
                    # "N associated members" dd, and values carry extra lines.
                    value = value.strip().split('\n')[0].strip()

                    if 'website' in label:
                        key = 'website'
                    elif 'phone' in label:
                        key = 'phone'
                    elif 'headquarters' in label or 'location' in label:
                        key = 'headquarters'
                    elif 'founded' in label:
                        key = 'founded'
                    elif 'industry' in label or 'industries' in label:
                        key = 'industry'
                    elif 'size' in label:
                        key = 'company_size'
                    elif 'type' in label:
                        key = 'company_type'
                    elif 'specialt' in label:
                        key = 'specialties'
                    else:
                        continue
                    if not overview[key]:
                        overview[key] = value
            
        except Exception as e:
            logger.debug(f"Error getting company overview: {e}")
        
        return overview
