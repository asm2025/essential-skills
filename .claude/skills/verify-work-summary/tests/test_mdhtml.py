"""The Markdown-to-HTML module shared with md2clip (the canonical copy lives under skills/md2clip)."""
from pathlib import Path

from conftest import REPO, SCRIPTS

HOSTILE = ('- <script>alert(1)</script> <img src="https://t.example/p.gif"> '
           '![x](C:/secret.png)\n')


def test_copies_are_identical():
    canonical = REPO / "skills" / "md2clip" / "scripts" / "mdhtml.py"
    copy = SCRIPTS / "ws" / "mdhtml.py"
    assert canonical.read_bytes() == copy.read_bytes(), (
        "copy skills/md2clip/scripts/mdhtml.py over skills/work-summary/scripts/ws/mdhtml.py")


def test_fragment_has_inline_styles(tmp_path):
    from ws.mdhtml import html_document, markdown_to_fragment

    md = "# Title\n\n| a | b |\n|---|---|\n| 1 | 2 |\n"
    fragment, warnings = markdown_to_fragment(
        md, breaks=False, base_dir=tmp_path, image_mode="embed", img_width=720)
    assert warnings == []
    assert "background-color: #4472C4" in fragment
    assert "font-size: 18pt" in fragment
    assert fragment.startswith('<div style="font-family: Calibri')
    doc = html_document(fragment)
    assert doc.startswith("<!DOCTYPE html>")
    assert '<meta charset="utf-8">' in doc


def test_untrusted_mode_escapes_html_and_images(tmp_path):
    from ws.mdhtml import markdown_to_fragment

    fragment, warnings = markdown_to_fragment(
        HOSTILE, breaks=False, base_dir=tmp_path, image_mode="embed", img_width=720,
        raw_html=False, images=False)
    assert "&lt;script&gt;" in fragment
    assert "&lt;img" in fragment
    assert "<script" not in fragment
    assert "<img" not in fragment
    assert "file:" not in fragment
    assert warnings == []

    trusted, _ = markdown_to_fragment(
        HOSTILE, breaks=False, base_dir=tmp_path, image_mode="embed", img_width=720)
    assert "<script>" in trusted


def test_untrusted_mode_ignores_the_working_folder(tmp_path):
    from ws.mdhtml import markdown_to_fragment

    def render():
        return markdown_to_fragment(
            "![x](a.png)\n", breaks=False, base_dir=tmp_path, image_mode="embed", img_width=720,
            images=False)

    before = render()
    (tmp_path / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 32)
    assert render() == before
    assert "<img" not in before[0]


def test_each_untrusted_flag_works_alone(tmp_path):
    from ws.mdhtml import markdown_to_fragment

    def render(md, **kw):
        return markdown_to_fragment(
            md, breaks=False, base_dir=tmp_path, image_mode="embed", img_width=720, **kw)[0]

    no_html = render(HOSTILE, raw_html=False)
    assert "&lt;script&gt;" in no_html and "<script" not in no_html

    no_images = render("![x](https://t.example/p.gif)\n", images=False)
    assert "<img" not in no_images
    assert "<img" in render("![x](https://t.example/p.gif)\n")


def test_untrusted_mode_links_are_not_hrefs(tmp_path):
    from ws.mdhtml import markdown_to_fragment

    md = "[a](file:///C:/secret.png) [b](javascript:alert(1))\n"
    fragment, _ = markdown_to_fragment(
        md, breaks=False, base_dir=tmp_path, image_mode="embed", img_width=720,
        raw_html=False, images=False)
    assert "href" not in fragment
    assert "file:///C:/secret.png" in fragment  # shown as text only

    trusted, _ = markdown_to_fragment(
        md, breaks=False, base_dir=tmp_path, image_mode="embed", img_width=720)
    assert 'href="file:///C:/secret.png"' in trusted
