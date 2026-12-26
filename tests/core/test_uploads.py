"""
Files that users have uploaded are opened from the address of the app, and nothing in them acts as the app: the scripts of a
page or of an svg opened by its address would read the screens of whoever has opened it and change the data for him.
"""
import asyncio
import io
from pathlib import Path

import aiohttp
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


# ── a file is never written over another one ────────────────────────────────────────────────────────────────────

@pytest.fixture(params=["all screens are open", "config.screens"])
def place(request, monkeypatch, new_user):
    """where the files come -> its address, and what a page adds to `POST /` (the application is built after that)"""
    monkeypatch.setattr(config, "upload_dir", "downloads")
    if request.param == "all screens are open":
        return Path("downloads"), {}
    monkeypatch.setattr(config, "screens", ["Other"])
    user = new_user()
    monkeypatch.setitem(server_mod.Unishare.sessions, user.session, user)
    return Path(user.uploads), {"session": user.session}


async def upload(client, asked, name, content):
    form = aiohttp.FormData(quote_fields=False)
    form.add_field("file", content if hasattr(content, "read") else io.BytesIO(content), filename=name)
    async with client.post("/", data=form, params=asked) as answer:
        return answer.status, await answer.text()


@pytest.mark.parametrize("name, others", [
    ("photo.jpg", ["photo_2.jpg", "photo_3.jpg"]), ("site.tar.gz", ["site_2.tar.gz", "site_3.tar.gz"]), ("note", ["note_2", "note_3"]),
    (".profile", [".profile_2", ".profile_3"]), ("v1.2 от 3.05.pdf", ["v1.2 от 3.05_2.pdf", "v1.2 от 3.05_3.pdf"]), ("photo_2.jpg", ["photo_2_2.jpg", "photo_2_3.jpg"])])
async def test_a_file_of_the_same_name_gets_another_one(place, client, name, others):
    """Every picture of a phone is image.jpg: the handler of one user got the one that another had sent."""
    folder, asked = place
    for number, saved in enumerate([name, *others]):
        assert await upload(client, asked, name, b"%d" % number) == (200, str(folder / saved))
    assert [(folder / saved).read_bytes() for saved in [name, *others]] == [b"0", b"1", b"2"]


async def test_files_of_one_name_that_come_together(place, client):
    folder, asked = place

    class Slow(io.BytesIO):
        """The one goes on while the other is on its way."""
        def read(self, size=-1):
            return super().read(min(size, 1000) if size > 0 else 1000)

    contents = [bytes([65 + number]) * 200_000 for number in range(5)]
    answers = await asyncio.gather(*(upload(client, asked, "photo.jpg", Slow(content)) for content in contents))
    assert [Path(path).read_bytes() for _, path in answers] == contents
    assert {path for _, path in answers} == {str(folder / name) for name in ("photo.jpg", *(f"photo_{i}.jpg" for i in range(2, 6)))}


async def test_the_name_may_be_as_long_as_that_of_a_file(place, client):
    """255 bytes: it is 127 letters of a Russian name."""
    folder, asked = place
    name = "я" * 125 + ".jpg"
    first, second = [await upload(client, asked, name, b"%d" % number) for number in range(2)]
    assert first == (200, str(folder / name)) and second == (200, str(folder / ("я" * 124 + "_2.jpg")))
    assert await upload(client, asked, "я" * 300 + ".jpg", b"long") == (200, str(folder / ("я" * 124 + "_3.jpg")))


async def test_a_file_that_has_not_come_whole_is_not_left(place, client):
    """It would stand there under its name, and the next one would get another."""
    folder, asked = place
    (folder / "old.txt").write_text("old")
    where = client.make_url("/").with_query(asked)
    reader, writer = await asyncio.open_connection(where.host, where.port)
    body = b'--x\r\nContent-Disposition: form-data; name="f"; filename="part.txt"\r\n\r\n' + b"a" * 300_000
    writer.write(f"POST {where.raw_path_qs} HTTP/1.1\r\nHost: {where.authority}\r\nContent-Length: 1000000\r\n"
                 "Content-Type: multipart/form-data; boundary=x\r\n\r\n".encode() + body)
    await writer.drain()
    for _ in range(100):
        if (folder / "part.txt").exists():
            break
        await asyncio.sleep(.02)
    else:
        pytest.fail("the file has not been begun")
    writer.close()
    for _ in range(100):
        if not (folder / "part.txt").exists():
            break
        await asyncio.sleep(.02)
    assert [path.name for path in folder.iterdir() if path.is_file()] == ["old.txt"]


async def test_a_file_that_is_too_large_leaves_the_other_one(place, client, monkeypatch):
    folder, asked = place
    monkeypatch.setattr(config, "upload_limit", 0.001)
    assert (await upload(client, asked, "a.txt", b"small"))[0] == 200
    status, _ = await upload(client, asked, "a.txt", b"x" * 100_000)
    assert status == (413 if asked else 200) and (folder / "a.txt").read_bytes() == b"small"
    assert (folder / "a_2.txt").exists() is not bool(asked)
