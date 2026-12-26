"""Unit tests for the company-page parsers (no network: HTML fixtures).

Fixtures mirror LinkedIn's signed-in markup as captured on 2026-12-14
(About tab, People tab) plus the logged-out public page where it differs.
"""
import pytest

from linkedin_scraper.scrapers.company import (
    parse_employees,
    parse_headcount,
    parse_related_pages,
)

pytestmark = pytest.mark.unit


def _doc(body: str) -> str:
    return f"<html><body><main>{body}</main></body></html>"


# --- headcount ---------------------------------------------------------------

ABOUT_SIZE_ROW = """
<dl><dt><h3>Company size</h3></dt>
<dd>10,001+ employees</dd>
<dd><span>229,058 associated members</span>
<span>LinkedIn members who've listed Microsoft as their current workplace</span></dd></dl>
"""


def test_headcount_prefers_associated_members_over_size_range():
    assert parse_headcount(_doc(ABOUT_SIZE_ROW)) == 229058


def test_headcount_people_tab_heading():
    assert parse_headcount(_doc("<h2>1,204 associated members</h2>")) == 1204


def test_headcount_logged_out_view_all_link():
    html = _doc('<a href="/search/results/people/">View all 229,058 employees</a>')
    assert parse_headcount(html) == 229058


def test_headcount_singular_and_k_suffix():
    assert parse_headcount(_doc("<p>1 associated member</p>")) == 1
    assert parse_headcount(_doc("<p>1.2K associated members</p>")) == 1200


def test_headcount_ignores_size_range_alone_and_code_blobs():
    html = _doc(
        "<dd>51-200 employees</dd>"
        '<code style="display:none">{"text":"999 associated members"}</code>'
    )
    assert parse_headcount(html) is None


def test_headcount_empty_input():
    assert parse_headcount("") is None


# --- related pages -----------------------------------------------------------

def _related_card(href, name, industry, label=None, followers=None):
    extra = f"<span>{label}</span>" if label else ""
    extra += f"<span>{followers}</span>" if followers else ""
    return f"""
    <li class="artdeco-list__item">
      <div class="artdeco-entity-lockup">
        <a aria-label="{name} page logo" href="{href}"><img alt="{name} page logo"></a>
        <a href="{href}">
          <div class="artdeco-entity-lockup__title">{name}</div>
          <div class="artdeco-entity-lockup__subtitle">{industry}</div>
          {extra}
        </a>
        <button aria-label="Follow {name}"><span>Follow</span></button>
      </div>
    </li>"""


def _rail(title, *cards):
    return f"<section><div><h2>{title}</h2></div><ul>{''.join(cards)}</ul></section>"


RELATED_HTML = _doc(
    _rail(
        "Affiliated pages",
        _related_card("https://www.linkedin.com/showcase/microsoft-design/",
                      "Microsoft Design", "Technology, Information and Internet",
                      label="Showcase page"),
        _related_card("https://www.linkedin.com/company/github/?trk=affiliated",
                      "GitHub", "Software Development"),
        _related_card("https://www.linkedin.com/showcase/microsoft-design/",
                      "Microsoft Design", "dup"),
    )
    + _rail(
        "Pages people also viewed",
        _related_card("https://www.linkedin.com/company/google/", "Google",
                      "Software Development", followers="42,881,013 followers"),
    )
)


def test_related_pages_split_by_link_kind_and_deduped():
    showcase, affiliated = parse_related_pages(RELATED_HTML)
    assert [(s.linkedin_url, s.name) for s in showcase] == [
        ("https://www.linkedin.com/showcase/microsoft-design/", "Microsoft Design"),
    ]
    assert [(a.linkedin_url, a.name) for a in affiliated] == [
        ("https://www.linkedin.com/company/github/", "GitHub"),
    ]


def test_related_pages_followers_none_when_not_shown():
    showcase, affiliated = parse_related_pages(RELATED_HTML)
    assert all(p.followers is None for p in showcase + affiliated)


def test_related_pages_ignore_similar_pages_sections():
    _, affiliated = parse_related_pages(RELATED_HTML)
    assert "Google" not in [a.name for a in affiliated]


def test_related_pages_read_followers_when_present():
    html = _doc(_rail(
        "Showcase pages",
        _related_card("/showcase/azure/", "Microsoft Azure", "Software Development",
                      followers="1,234,567 followers"),
    ))
    showcase, _ = parse_related_pages(html)
    assert showcase[0].linkedin_url == "https://www.linkedin.com/showcase/azure/"
    assert showcase[0].followers == "1,234,567"


def test_related_pages_none_found():
    assert parse_related_pages(_doc("<p>nothing here</p>")) == ([], [])


# --- employees ---------------------------------------------------------------

LONG_HEADLINE = (
    "Lecturer, Deputy Staff Officer Human Capital Development , Administrator , "
    "Peace Support Operations, Human Capital Management and Development consultant, "
    "Training &amp; Human Rights specialist and Climate Change management"
)


def _people_card(slug, name, headline, query="?miniProfileUrn=urn%3Ali%3Afs_miniProfile%3AX"):
    href = f"https://www.linkedin.com/in/{slug}{query}" if slug else None
    link_open = f'<a href="{href}">' if href else "<span>"
    link_close = "</a>" if href else "</span>"
    return f"""
    <li class="grid org-people-profile-card__profile-card-spacing"><div><section>
      <div class="artdeco-entity-lockup">
        <div class="artdeco-entity-lockup__image">{link_open}{link_close}</div>
        <div class="artdeco-entity-lockup__content">
          <div class="artdeco-entity-lockup__title">{link_open}
            <div class="lt-line-clamp lt-line-clamp--single-line"> {name} </div>
          {link_close}</div>
          <div class="artdeco-entity-lockup__subtitle"><div class="t-14">
            <div class="lt-line-clamp lt-line-clamp--multi-line"> {headline} </div>
          </div></div>
        </div>
      </div>
      <footer><button><span>Message</span></button></footer>
    </section></div></li>"""


def _alumni_card(slug, name, headline):
    return f"""
    <li class="artdeco-list__item"><div class="artdeco-entity-lockup">
      <a href="https://www.linkedin.com/in/{slug}"><img alt=""></a>
      <a href="https://www.linkedin.com/in/{slug}"><div>
        <div class="display-flex">
          <div class="artdeco-entity-lockup__title"> {name} </div>
          <div class="artdeco-entity-lockup__badge"><span class="a11y-text">3rd+</span>
            <span aria-hidden="true"> ·&nbsp;3rd+ </span></div>
        </div>
        <div class="artdeco-entity-lockup__subtitle"><span> {headline} </span></div>
      </div></a></div></li>"""


PEOPLE_HTML = f"""<html><body>
<header><a href="https://www.linkedin.com/in/me/">Me</a></header>
<main><h2>229,058 associated members</h2></main>
<div><h2>People you may know</h2><ul>
  {_people_card("talkmore-hlabano-100759b1", "Talkmore Hlabano", LONG_HEADLINE)}
  {_people_card("fungai-moneo", "Fungai K Moneo", "Information Technology Specialist at Microsoft")}
  {_people_card(None, "LinkedIn Member", "Software Engineer at Microsoft")}
  {_people_card("sncrowe", "Sarah Crowe", "GM Strategy &amp; Operations at Microsoft")}
</ul><button>Show more results</button></div>
<div><h2>School alumni that work here</h2><ul>
  {_alumni_card("sncrowe", "Sarah Crowe", "GM Strategy &amp; Operations at Microsoft")}
  {_alumni_card("derekhume", "Derek Hume", "Program Architect @ Microsoft | Azure Platform Engineering")}
</ul></div>
</body></html>"""


def test_employees_parsed_in_order_deduped_across_sections():
    employees = parse_employees(PEOPLE_HTML)
    assert [e.name for e in employees] == [
        "Talkmore Hlabano", "Fungai K Moneo", "Sarah Crowe", "Derek Hume",
    ]


def test_employee_urls_are_canonical_without_query():
    employees = parse_employees(PEOPLE_HTML)
    assert employees[0].linkedin_url == (
        "https://www.linkedin.com/in/talkmore-hlabano-100759b1/"
    )
    assert all("?" not in e.linkedin_url for e in employees)


def test_long_headline_comes_back_whole():
    first = parse_employees(PEOPLE_HTML)[0]
    assert first.designation == LONG_HEADLINE.replace("&amp;", "&")
    assert first.designation.endswith("Climate Change management")


def test_degree_badge_not_in_name_or_headline():
    derek = parse_employees(PEOPLE_HTML)[-1]
    assert derek.name == "Derek Hume"
    assert derek.designation == "Program Architect @ Microsoft | Azure Platform Engineering"


def test_hidden_linkedin_members_and_header_links_dropped():
    names = [e.name for e in parse_employees(PEOPLE_HTML)]
    assert "LinkedIn Member" not in names
    assert "Me" not in names  # header link is not inside a card


def test_employees_text_fallback_without_lockup_classes():
    html = _doc("""<ul><li>
      <a href="/in/jane-doe-1/"><span>Jane Doe</span></a>
      <span>· 2nd</span>
      <span>Chief Geologist at Acme Mining</span>
      <button>Connect</button>
    </li></ul>""")
    [jane] = parse_employees(html)
    assert (jane.name, jane.designation, jane.linkedin_url) == (
        "Jane Doe", "Chief Geologist at Acme Mining",
        "https://www.linkedin.com/in/jane-doe-1/",
    )


MEMBER_ID = "ACoAAFrh3zYBcU7lw3t3XW1ErTxNSY1vvu4XjIM"


def test_card_with_member_id_and_vanity_links_gives_one_vanity_employee():
    html = _doc(f"""<ul><li>
      <a href="https://www.linkedin.com/in/{MEMBER_ID}?miniProfileUrn=x"></a>
      <div class="artdeco-entity-lockup__title">
        <a href="https://www.linkedin.com/in/hossam-hassan-89a777366/">Hossam Hassan</a></div>
      <div class="artdeco-entity-lockup__subtitle">IT Manager Cairo</div>
    </li></ul>""")
    [hossam] = parse_employees(html)
    assert hossam.linkedin_url == "https://www.linkedin.com/in/hossam-hassan-89a777366/"


@pytest.mark.parametrize("member_id_first", [True, False])
def test_same_member_in_two_sections_merged_keeping_vanity_url(member_id_first):
    vanity = _alumni_card("hossam-hassan-89a777366", "Hossam Hassan", "IT Manager Cairo")
    opaque = _alumni_card(MEMBER_ID, "Hossam Hassan", "IT Manager Cairo")
    cards = opaque + vanity if member_id_first else vanity + opaque
    [hossam] = parse_employees(_doc(f"<ul>{cards}</ul>"))
    assert hossam.linkedin_url == "https://www.linkedin.com/in/hossam-hassan-89a777366/"


def test_employees_empty_or_blocked_page():
    assert parse_employees("") == []
    assert parse_employees(_doc("<h1>Sign in to see who you already know</h1>")) == []


def _listitem_card(slug, name, headline, note):
    url = f"https://www.linkedin.com/in/{slug}/"
    line = f"<p><span>{headline}</span></p>" if headline else ""
    return (
        f'<div><div role="listitem"><div><a href="{url}"></a><a href="{url}"><div>'
        f'<p><a href="{url}"><span>{name}</span></a></p><p>\u00b7 3rd</p>{line}'
        f"<p><span>{note}</span></p></div></a><button><span>Follow</span></button></div></div></div>"
    )


def test_employees_in_role_listitem_cards():
    """The People tab without <li> or design-system classes."""
    cards = (
        _listitem_card("tariro-example", "Tariro Example", "Finance Manager at Acme", "Rudo is a mutual connection")
        + _listitem_card("farai-example", "Farai Example", "", "Based on your profile")
    )
    pile = (
        '<div role="listitem"><a href="https://www.linkedin.com/company/acme/people/">'
        "<p>1 employee attended Example University</p></a>"
        '<a href="https://www.linkedin.com/in/tariro-example/"><span>Tariro</span></a></div>'
    )
    found = parse_employees(_doc(f'{pile}<div role="list">{cards}</div>'))
    assert [(e.name, e.designation, e.linkedin_url) for e in found] == [
        ("Tariro Example", "Finance Manager at Acme", "https://www.linkedin.com/in/tariro-example/"),
        ("Farai Example", None, "https://www.linkedin.com/in/farai-example/"),
    ]
