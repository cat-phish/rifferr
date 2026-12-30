"""Safety report entries for steps that send data to an AI provider (AI-CORE-20)."""

from __future__ import annotations

import textwrap

from rifferr.core.workflow import load_workflow, safety_report


def ai_findings(src: str) -> list[tuple[str, str, str]]:
    wf, _ = load_workflow(textwrap.dedent(src), "wf.yaml")
    return [
        (f.step_id, f.kind, f.detail)
        for f in safety_report(wf).findings
        if f.kind in ("ai_request", "path_sent")
    ]


def test_AI_CORE_20_ai_block_is_listed_with_what_it_sends() -> None:
    got = ai_findings(
        """
        name: t
        steps:
          - id: pick
            uses: shell
            with:
              run: "true"
              ai: {context: [albumartist, album, path], provider: local}
        """
    )
    assert got[0][:2] == ("pick", "ai_request")
    assert "albumartist, album, path" in got[0][2]
    assert "provider 'local'" in got[0][2]
    assert "leaves this machine" in got[0][2]
    assert got[1] == ("pick", "path_sent", "sends the file path field 'path' to the AI provider")


def test_AI_CORE_20_default_provider_and_no_ai() -> None:
    got = ai_findings(
        """
        name: t
        steps:
          - id: pick
            uses: shell
            with: {run: "true", ai: {}}
          - id: plain
            uses: shell
            with: {run: "true"}
        """
    )
    assert got == [
        (
            "pick",
            "ai_request",
            "sends album data (no album fields) to the profile's default provider, and with "
            "questions reviewers ask about the album; it leaves this machine unless the "
            "provider's host is local",
        )
    ]


def test_AI_SUGGEST_17_track_fields_are_listed_and_track_paths_warn() -> None:
    got = ai_findings(
        """
        name: t
        steps:
          - id: bucket
            uses: shell
            with:
              run: "true"
              ai: {context: [albumartist, tracks.artist, tracks.path, tracks.artpath]}
        """
    )
    assert got[0][:2] == ("bucket", "ai_request")
    assert "albumartist, tracks.artist, tracks.path, tracks.artpath" in got[0][2]
    assert got[1:] == [
        ("bucket", "path_sent", "sends the file path field 'tracks.artpath' to the AI provider"),
        ("bucket", "path_sent", "sends the file path field 'tracks.path' to the AI provider"),
    ]


def test_AI_CORE_20_library_editions_lists_ai_and_ask_ai() -> None:
    """B-274: ``ai: unsure`` is a string, not a block, and Ask AI works even with ``ai: off``,
    so every library.editions step sends both copies' data to the default provider."""
    got = ai_findings(
        """
        name: t
        steps:
          - id: editions
            uses: library.editions
            apply: review
            with: {scope: library, ai: unsure}
          - id: quiet
            uses: library.editions
            apply: review
            with: {scope: library}
        """
    )
    assert [g[:2] for g in got] == [
        ("editions", "ai_request"),
        ("editions", "path_sent"),
        ("quiet", "ai_request"),
        ("quiet", "path_sent"),
    ]
    assert "groups the rules can't tell apart" in got[0][2]
    assert "Ask AI" in got[2][2]
    assert "groups" not in got[2][2]


def test_EDITION_RENAMES_6_move_with_lists_library_renames() -> None:
    wf, _ = load_workflow(
        textwrap.dedent(
            """
            name: t
            steps:
              - id: editions
                uses: library.editions
                apply: review
                with: {scope: run, move_with: final-move}
              - id: final-move
                uses: library.move
                apply: review
            """
        ),
        "wf.yaml",
    )
    got = [
        f for f in safety_report(wf).findings if f.step_id == "editions" and f.kind == "file_move"
    ]
    assert len(got) == 1
    assert "final-move" in got[0].detail
    assert "already in the library" in got[0].detail
