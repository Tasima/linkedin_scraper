"""The closed vocabularies OpenOutFind's discovery searches in, and place spelling.

``COUNTRIES``, ``country_name``, ``_folded`` and ``as_place`` are copied from the
OpenOutFind fork's ``openoutfind/discovery.py`` (commit 6f63764): the countries Lead
Finder's ``lead_location`` takes, as its taxonomy spells them (209 values less
``Other`` and the comma-holding Bonaire). The fork sends the country in this spelling
and compares a row's ``contact_location_country`` to it lowercased, so every country
this adapter stores is one of these strings.

``LINKEDIN_COUNTRY_ALIASES`` is ours: the names LinkedIn writes in a profile's or a
company's location that the list spells differently.
"""

from __future__ import annotations

import unicodedata
from typing import Optional

# Lead Finder's ``lead_seniority`` vocabulary (fork: ``discovery.Seniority``).
SENIORITIES = (
    "owner", "founder", "c_suite", "partner", "vp", "head",
    "director", "manager", "senior", "mid-level", "entry", "intern",
)

COUNTRIES: tuple[str, ...] = (
    'United States', 'Canada', 'United Kingdom', 'Australia', 'Afghanistan', 'Albania',
    'Algeria', 'Andorra', 'Angola', 'Antigua and Barbuda', 'Argentina', 'Armenia', 'Austria',
    'Azerbaijan', 'Bahamas', 'Bahrain', 'Bangladesh', 'Barbados', 'Belarus', 'Belgium',
    'Belize', 'Benin', 'Bhutan', 'Bolivia', 'Bosnia and Herzegovina', 'Botswana', 'Brazil',
    'Brunei', 'Bulgaria', 'Burkina Faso', 'Burundi', 'Cabo Verde', 'Cambodia', 'Cameroon',
    'Central African Republic', 'Chad', 'Chile', 'China', 'Cocos (Keeling) Islands', 'Colombia',
    'Comoros', 'Congo', 'Costa Rica', 'Croatia', 'Cuba', 'Cyprus', 'Czechia', "Côte d'Ivoire",
    'Democratic Republic of the Congo', 'Denmark', 'Djibouti', 'Dominica', 'Dominican Republic',
    'Ecuador', 'Egypt', 'El Salvador', 'Equatorial Guinea', 'Eritrea', 'Estonia', 'Eswatini',
    'Ethiopia', 'Fiji', 'Finland', 'France', 'Gabon', 'Gambia', 'Georgia', 'Germany', 'Ghana',
    'Greece', 'Grenada', 'Guatemala', 'Guinea', 'Guinea-Bissau', 'Guyana', 'Haiti',
    'Heard and McDonald Islands', 'Holy See', 'Honduras', 'Hong Kong', 'Hungary', 'Iceland',
    'India', 'Indonesia', 'Iran', 'Iraq', 'Ireland', 'Israel', 'Italy', 'Jamaica', 'Japan',
    'Jersey', 'Jordan', 'Kazakhstan', 'Kenya', 'Kiribati', 'Kosovo', 'Kuwait', 'Kyrgyzstan',
    'Laos', 'Latvia', 'Lebanon', 'Lesotho', 'Liberia', 'Libya', 'Liechtenstein', 'Lithuania',
    'Luxembourg', 'Madagascar', 'Malawi', 'Malaysia', 'Maldives', 'Mali', 'Malta',
    'Marshall Islands', 'Mauritania', 'Mauritius', 'Mexico', 'Micronesia', 'Moldova', 'Monaco',
    'Mongolia', 'Montenegro', 'Morocco', 'Mozambique', 'Myanmar', 'Namibia', 'Nauru', 'Nepal',
    'Netherlands', 'New Zealand', 'Nicaragua', 'Niger', 'Nigeria', 'North Korea',
    'North Macedonia', 'Norway', 'Oman', 'Pakistan', 'Palau', 'Palestine State', 'Panama',
    'Papua New Guinea', 'Paraguay', 'Peru', 'Philippines', 'Poland', 'Portugal', 'Qatar',
    'Romania', 'Russia', 'Rwanda', 'Saint Kitts and Nevis', 'Saint Lucia',
    'Saint Pierre and Miquelon', 'Saint Vincent and the Grenadines', 'Samoa', 'San Marino',
    'Sao Tome and Principe', 'Saudi Arabia', 'Senegal', 'Serbia', 'Seychelles', 'Sierra Leone',
    'Singapore', 'Slovakia', 'Slovenia', 'Solomon Islands', 'Somalia', 'South Africa',
    'South Georgia and South Sandwich Islands', 'South Korea', 'South Sudan', 'Spain',
    'Sri Lanka', 'Sudan', 'Suriname', 'Svalbard and Jan Mayen', 'Sweden', 'Switzerland',
    'Syria', 'Taiwan', 'Tajikistan', 'Tanzania', 'Thailand', 'Timor-Leste', 'Togo', 'Tonga',
    'Trinidad and Tobago', 'Tunisia', 'Turkey', 'Turkmenistan', 'Tuvalu',
    'U.S. Outlying Islands', 'Uganda', 'Ukraine', 'United Arab Emirates', 'Uruguay',
    'Uzbekistan', 'Vanuatu', 'Venezuela', 'Vietnam', 'Wallis and Futuna', 'Yemen', 'Zambia',
    'Zimbabwe', 'Åland',
)


def _folded(name) -> str:
    """A country name compared without case, accents, a curly apostrophe or spacing."""
    decomposed = unicodedata.normalize("NFKD", str(name or "").replace("\u2019", "'"))
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(plain.casefold().split())


_COUNTRY_BY_FOLDED = {_folded(name): name for name in COUNTRIES}

# LinkedIn's spelling -> the list's. Keys are folded (``_folded``).
LINKEDIN_COUNTRY_ALIASES = {
    _folded(alias): country
    for alias, country in (
        ("Türkiye", "Turkey"),
        ("Hong Kong SAR", "Hong Kong"),
        ("Cape Verde", "Cabo Verde"),
        ("The Gambia", "Gambia"),
        ("Swaziland", "Eswatini"),
        ("Republic of the Congo", "Congo"),
        ("Congo (Brazzaville)", "Congo"),
        ("Congo (DRC)", "Democratic Republic of the Congo"),
        ("East Timor", "Timor-Leste"),
        ("Palestinian Territories", "Palestine State"),
        ("Palestine", "Palestine State"),
        ("The Bahamas", "Bahamas"),
    )
}


def country_name(name) -> Optional[str]:
    """*name* in the list's spelling, or ``None`` if the list has no such country.

    Case, accents and a curly apostrophe are ignored (``cote d'ivoire`` is
    ``Côte d'Ivoire``), as in the fork. Nothing else is guessed: ``Ivory Coast`` is
    ``None``. Use :func:`linkedin_country` for a name read off LinkedIn.
    """
    return _COUNTRY_BY_FOLDED.get(_folded(name))


def linkedin_country(name) -> Optional[str]:
    """A country as LinkedIn writes it, in the list's spelling, or ``None``."""
    folded = _folded(name)
    return _COUNTRY_BY_FOLDED.get(folded) or LINKEDIN_COUNTRY_ALIASES.get(folded)


# Words a place name keeps lowercase (fork: ``discovery._PLACE_CONNECTIVES``).
_PLACE_CONNECTIVES = frozenset({"and", "of", "the"})


def as_place(name) -> str:
    """One place name in title case, ``and``/``of``/``the`` kept lowercase after the
    first word: how the fork writes a state into a search (fork: ``discovery.as_place``).
    """
    words = str(name or "").strip().split()
    return " ".join(
        word if index and word.lower() in _PLACE_CONNECTIVES else word[:1].upper() + word[1:]
        for index, word in enumerate(words)
    )
