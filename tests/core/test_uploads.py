"""
Files that users have uploaded are opened from the address of the app, and nothing in them acts as the app: the scripts of a
page or of an svg opened by its address would read the screens of whoever has opened it and change the data for him.
"""
from pathlib import Path

import pytest

import unisi.server as server_mod

config = server_mod.config
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("clean_state")]

PAGE = "<script>document.title = 'run'</script>"


@pytest.fixture(params=["all screens are open", "config.screens"])
def files(request, monkeypatch):
    """a folder of upload_dir whose files are given to who asks for them -> its address (the application is built after that)"""
    monkeypatch.setattr(config, "upload_dir", "downloads")
    if request.param == "config.screens":
        monkeypatch.setattr(config, "screens", ["Other"])
        monkeypatch.setattr(server_mod.session_registry, "knows", lambda session: session == "known-1")
    Path("downloads/known-1/pages/deep").mkdir(parents=True)
    return "/downloads/known-1"


async def headers(client, address, **asked):
    async with client.get(address, **asked) as answer:
        assert answer.status in (200, 206), answer.status
        return answer.headers.get("X-Content-Type-Options"), answer.headers.get("Content-Security-Policy")


@pytest.mark.parametrize("name", ["note.html", "NOTE.HTM", "cat.svg", "feed.xml", "style.xsl", "список дел.html"])
async def test_scripts_of_a_document_do_not_run(files, client, name):
    Path("." + files, name).write_text(PAGE)
    assert await headers(client, f"{files}/{name}") == ("nosniff", "sandbox")
    assert await headers(client, f"{files}/{name}", headers={"Range": "bytes=0-9"}) == ("nosniff", "sandbox")


@pytest.mark.parametrize("name", ["photo.png", "clip.mp4", "remark.txt", "scan.pdf", "code.js", "data.json", "noname", "page.unknown", "table.docx"])
async def test_no_other_file_is_taken_for_a_document(files, client, name):
    Path("." + files, name).write_text(PAGE)
    assert await headers(client, f"{files}/{name}") == ("nosniff", None)


async def test_the_file_is_as_it_was_uploaded(files, client):
    Path("." + files, "note.html").write_text(PAGE)
    async with client.get(f"{files}/note.html") as answer:
        assert await answer.text() == PAGE and answer.content_type == "text/html"
        etag = answer.headers["ETag"]
    async with client.get(f"{files}/note.html", headers={"If-None-Match": etag}) as answer:
        assert answer.status == 304
    async with client.head(f"{files}/note.html") as answer:
        assert answer.status == 200 and answer.headers["Content-Security-Policy"] == "sandbox"
    async with client.get(f"{files}/note.html", headers={"Range": "bytes=1-6"}) as answer:
        assert answer.status == 206 and await answer.text() == "script"


async def test_the_pages_of_the_app_itself(files, client, monkeypatch):
    """They are in a folder of public_dirs: the address is the same, if it is one of upload_dir."""
    monkeypatch.setattr(config, "public_dirs", ["downloads/known-1/pages"])
    for name in "pages/report.html", "pages/deep/chart.svg", "note.html":
        Path("." + files, name).write_text(PAGE)
    assert await headers(client, f"{files}/pages/report.html") == await headers(client, f"{files}/pages/deep/chart.svg") == (None, None)
    assert await headers(client, f"{files}/note.html") == ("nosniff", "sandbox")


@pytest.mark.parametrize("public", ["downloads", "."])
async def test_public_dirs_with_the_whole_of_upload_dir(files, client, monkeypatch, public):
    """What users upload is there too."""
    monkeypatch.setattr(config, "public_dirs", [public])
    Path("." + files, "note.html").write_text(PAGE)
    assert await headers(client, f"{files}/note.html") == ("nosniff", "sandbox")
    assert await headers(client, str(Path("." + files, "note.html").resolve())) == ("nosniff", "sandbox")


async def test_files_out_of_upload_dir(files, client, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "public_dirs", [str(tmp_path)])
    (tmp_path / "page.html").write_text(PAGE)
    assert await headers(client, f"{tmp_path}/page.html") == (None, None)
    assert await headers(client, "/") == (None, None)               # the web client


async def test_what_is_not_there(files, client):
    for address in "/downloads", "/downloads/", files, f"{files}/pages/", f"{files}/no.html", f"{files}/..%2f..%2fconfig.py", "/downloads//etc/passwd":
        async with client.get(address) as answer:
            assert answer.status == 404, address
