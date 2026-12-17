"""Named lists of manual search links for choice cards: the profile's
``choices`` settings and how a ``tags.choose`` step names them (F-SEARCH-LINKS,
F-REVIEW-POLISH REVIEW-POLISH-3, -4)."""

from __future__ import annotations

from typing import Annotated, Final

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from rifferr.core.covers import SearchLink, unique_link_names

_FROZEN = ConfigDict(frozen=True, extra="forbid")

LINK_LIST_PATTERN: Final = r"^[a-z][a-z0-9_-]{0,39}$"
LinkListName = Annotated[str, Field(pattern=LINK_LIST_PATTERN)]
LinkList = Annotated[list[SearchLink], AfterValidator(unique_link_names)]


def builtin_link_lists() -> dict[str, list[SearchLink]]:
    """The built-in choice link lists (F-SEARCH-LINKS SEARCH-LINKS-3). None names a field."""
    return {
        "artist": [
            SearchLink(
                name="Discogs", url="https://www.discogs.com/search/?q={artist}&type=artist"
            ),
            SearchLink(
                name="RateYourMusic",
                url="https://rateyourmusic.com/search?searchterm={artist}&searchtype=a",
            ),
            SearchLink(name="Last.fm", url="https://www.last.fm/search/artists?q={artist}"),
        ],
        # artist and album (B-168, author 2026-12-03)
        "release": [
            SearchLink(
                name="Discogs", url="https://www.discogs.com/search/?q={query}&type=release"
            ),
            SearchLink(
                name="MusicBrainz", url="https://musicbrainz.org/search?query={query}&type=release"
            ),
            SearchLink(
                name="RateYourMusic",
                url="https://rateyourmusic.com/search?searchterm={query}&searchtype=l",
            ),
            SearchLink(name="Last.fm", url="https://www.last.fm/search/albums?q={query}"),
        ],
    }


class SearchLinkGroup(BaseModel):
    """One named list of search links on a choice card (REVIEW-POLISH-4)."""

    model_config = _FROZEN

    name: str
    links: list[SearchLink]


class ChoiceSettings(BaseModel):
    """``choices`` in ``profile.yaml`` (SEARCH-LINKS-2, -3)."""

    model_config = ConfigDict(extra="forbid")

    search_links: dict[LinkListName, LinkList] = Field(
        default_factory=dict[str, list[SearchLink]],
        description="Named lists of manual search pages; a tags.choose step picks one by name. "
        "A built-in list (artist) the profile doesn't name keeps its built-in entries",
    )
    group_when: str | None = Field(
        default=None,
        min_length=1,
        description="Backend query for every tags.choose step without its own group_when: "
        "albums that don't match always get their own review card (CHOICE-GROUPS-15)",
    )

    def link_lists(self) -> dict[str, list[SearchLink]]:
        return {**builtin_link_lists(), **self.search_links}

    def link_list(self, name: str) -> list[SearchLink] | None:
        return self.link_lists().get(name)

    def link_groups(self, names: list[str]) -> list[SearchLinkGroup]:
        """The named lists in order, leaving out ones the profile lacks or left empty."""
        lists = self.link_lists()
        return [SearchLinkGroup(name=n, links=lists[n]) for n in names if lists.get(n)]

    def missing_list_warnings(self, names: list[str]) -> list[str]:
        """A log warning per named list the profile lacks (SEARCH-LINKS-5, REVIEW-POLISH-3)."""
        have = ", ".join(sorted(self.link_lists()))
        return [
            f"warning: search_links: the profile has no list '{name}' in "
            f"choices.search_links (it has: {have}); the cards don't show it"
            for name in names
            if self.link_list(name) is None
        ]


def link_names(search_links: str | list[str] | None) -> list[str]:
    """A step's search_links as list names, duplicates dropped (REVIEW-POLISH-3)."""
    names = [search_links] if isinstance(search_links, str) else search_links
    return list(dict.fromkeys(names or []))
