"""Write Icon node: the .ico it writes is read back byte by byte, so the
layout Windows needs (size table, bottom-up BGRA, doubled height, mask) is
checked directly rather than through a reader that might be forgiving."""
import struct

import pytest

from tests.test_stdlib_nodes import run_node

TYPE = "flograph.io.write_icon"


def png_bytes(width, height, rgba=(255, 0, 0, 255)):
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage

    image = QImage(width, height, QImage.Format_ARGB32)
    image.fill(QColor(*rgba))
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


def write_png(path, width, height, rgba=(255, 0, 0, 255)):
    path.write_bytes(png_bytes(width, height, rgba))
    return path


def read_ico(path):
    """{side: (bitmap header fields, bgra rows top-down, mask rows top-down)}."""
    data = path.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data, 0)
    assert (reserved, kind) == (0, 1)
    out = {}
    end = 6 + 16 * count
    for i in range(count):
        w, h, colours, res, planes, bpp, size, offset = struct.unpack_from(
            "<BBBBHHII", data, 6 + 16 * i)
        side = w or 256
        assert (h or 256) == side and colours == 0 and res == 0
        assert (planes, bpp) == (1, 32)
        assert offset == end, "images must follow each other with no gaps"
        end += size
        header = struct.unpack_from("<IiiHHIIiiII", data, offset)
        assert header[:6] == (40, side, side * 2, 1, 32, 0)
        row = side * 4
        mask_row = (side + 31) // 32 * 4
        assert size == 40 + row * side + mask_row * side == 40 + header[6]
        pix = data[offset + 40:offset + 40 + row * side]
        mask = data[offset + 40 + row * side:offset + size]
        rows = [pix[y * row:(y + 1) * row] for y in range(side)][::-1]
        masks = [mask[y * mask_row:(y + 1) * mask_row] for y in range(side)][::-1]
        out[side] = (header, rows, masks)
    assert end == len(data), "no trailing bytes"
    return out


def pixel(rows, x, y):
    b, g, r, a = rows[y][x * 4:x * 4 + 4]
    return r, g, b, a


def masked(masks, x, y):
    return bool(masks[y][x >> 3] & (0x80 >> (x & 7)))


def test_writes_every_size_next_to_the_source(registry, tmp_path):
    src = write_png(tmp_path / "logo.png", 300, 200)
    out = run_node(registry, TYPE, {"path": str(src)})
    assert out["path"] == str(tmp_path / "logo.ico")
    icons = read_ico(tmp_path / "logo.ico")
    assert sorted(icons) == [16, 24, 32, 48, 64, 128, 256]


def test_icon_gets_normal_permissions_and_no_leftovers(registry, tmp_path):
    import os
    import stat

    src = write_png(tmp_path / "logo.png", 32, 32)
    run_node(registry, TYPE, {"path": str(src), "sizes": "16"})
    ico = tmp_path / "logo.ico"
    assert stat.S_IMODE(os.stat(ico).st_mode) == stat.S_IMODE(os.stat(src).st_mode)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["logo.ico", "logo.png"]


def test_pad_keeps_colour_and_makes_the_margin_transparent(registry, tmp_path):
    src = write_png(tmp_path / "wide.png", 300, 200)
    run_node(registry, TYPE, {"path": str(src), "sizes": "256, 16"})
    icons = read_ico(tmp_path / "wide.ico")
    _h, rows, masks = icons[256]
    # 300x200 padded to a square: red in the middle (not swapped to blue),
    # transparent above and below, and the mask agrees.
    assert pixel(rows, 128, 128) == (255, 0, 0, 255)
    assert not masked(masks, 128, 128)
    assert pixel(rows, 0, 0)[3] == 0 and masked(masks, 0, 0)
    assert pixel(rows, 255, 255)[3] == 0 and masked(masks, 255, 255)
    # 256x(170.67 -> 171) band, centred: its top edge sits near y=42
    assert pixel(rows, 128, 30)[3] == 0
    assert pixel(rows, 128, 60) == (255, 0, 0, 255)


def test_crop_and_stretch_fill_the_square(registry, tmp_path):
    src = write_png(tmp_path / "wide.png", 300, 200)
    for shape in ("Crop to square", "Stretch"):
        out = tmp_path / f"{shape[:4]}.ico"
        run_node(registry, TYPE, {"path": str(src), "output": str(out),
                                  "sizes": "32", "shape": shape})
        _h, rows, masks = read_ico(out)[32]
        assert pixel(rows, 0, 0) == (255, 0, 0, 255)
        assert not any(any(m) for m in masks)


def test_takes_an_image_node_output_and_a_data_uri(registry, tmp_path):
    import base64

    data = png_bytes(64, 64, (0, 128, 255, 255))
    out = tmp_path / "from_node"  # no extension: .ico is added
    run_node(registry, TYPE, {"output": str(out), "sizes": "16"},
             source={"bytes": data, "path": None, "mime": "image/png"})
    assert pixel(read_ico(tmp_path / "from_node.ico")[16][1], 8, 8) == (0, 128, 255, 255)

    uri = "data:image/png;base64," + base64.b64encode(data).decode()
    out2 = tmp_path / "from_uri.ico"
    run_node(registry, TYPE, {"output": str(out2), "sizes": "16"}, source=uri)
    assert 16 in read_ico(out2)


def test_pillow_reads_it_when_installed(registry, tmp_path):
    Image = pytest.importorskip("PIL.Image")
    src = write_png(tmp_path / "logo.png", 512, 512, (10, 200, 30, 255))
    run_node(registry, TYPE, {"path": str(src)})
    with Image.open(tmp_path / "logo.ico") as im:
        assert sorted(im.info["sizes"]) == [(s, s) for s in (16, 24, 32, 48, 64, 128, 256)]
        im.size = (48, 48)
        assert im.convert("RGBA").getpixel((24, 24)) == (10, 200, 30, 255)


def test_svg_is_drawn_at_full_size(registry, tmp_path):
    from PySide6.QtGui import QImageReader

    if b"svg" not in [bytes(f) for f in QImageReader.supportedImageFormats()]:
        pytest.skip("Qt SVG image plugin not installed")
    svg = tmp_path / "dot.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16">'
                   '<rect width="16" height="16" fill="#00ff00"/></svg>')
    ctx_out = run_node(registry, TYPE, {"path": str(svg), "sizes": "256"})
    _h, rows, _m = read_ico(tmp_path / "dot.ico")[256]
    assert pixel(rows, 255, 255) == (0, 255, 0, 255)
    assert ctx_out["path"].endswith("dot.ico")


@pytest.mark.parametrize("sizes, message", [
    ("300", "1 to 256"),
    ("big", "not a size"),
    (" , ", "no sizes"),
])
def test_bad_sizes(registry, tmp_path, sizes, message):
    src = write_png(tmp_path / "a.png", 32, 32)
    with pytest.raises(ValueError, match=message):
        run_node(registry, TYPE, {"path": str(src), "sizes": sizes})


def test_needs_a_source(registry):
    with pytest.raises(ValueError, match="no image given"):
        run_node(registry, TYPE, {})


def test_a_string_source_needs_an_output(registry):
    import base64
    uri = "data:image/png;base64," + base64.b64encode(png_bytes(8, 8)).decode()
    with pytest.raises(ValueError, match="no icon file set"):
        run_node(registry, TYPE, {}, source=uri)


def test_never_overwrites_an_ico_source(registry, tmp_path):
    src = write_png(tmp_path / "a.png", 32, 32)
    run_node(registry, TYPE, {"path": str(src), "sizes": "16"})
    with pytest.raises(ValueError, match="already an .ico"):
        run_node(registry, TYPE, {"path": str(tmp_path / "a.ico")})


def test_unreadable_source(registry, tmp_path):
    junk = tmp_path / "junk.png"
    junk.write_bytes(b"\x89PNG\r\n\x1a\n" + b"not really")
    with pytest.raises(ValueError, match="could not read"):
        run_node(registry, TYPE, {"path": str(junk)})


# --------------------------------------------------------- apply to shortcut

def test_updates_a_url_shortcut_in_place(registry, tmp_path):
    src = write_png(tmp_path / "logo.png", 32, 32)
    url = tmp_path / "Site.url"
    url.write_bytes(b"[{000214A0-0000-0000-C000-000000000046}]\r\nProp3=19,11\r\n"
                    b"[InternetShortcut]\r\nIDList=\r\nURL=https://example.com/\r\n"
                    b"IconIndex=3\r\nIconFile=C:\\old.ico\r\n")
    out = run_node(registry, TYPE, {"path": str(src), "sizes": "16",
                                    "shortcut": str(url)})
    text = url.read_bytes().decode()
    assert "\r\n" in text and "\n" not in text.replace("\r\n", "")
    lines = text.split("\r\n")
    assert f"IconFile={out['path']}" in lines and "IconIndex=0" in lines
    assert "C:\\old.ico" not in text and "IconIndex=3" not in text
    assert "URL=https://example.com/" in lines and "Prop3=19,11" in lines


def test_updates_a_desktop_launcher_only_in_its_main_section(registry, tmp_path):
    src = write_png(tmp_path / "logo.png", 32, 32)
    entry = tmp_path / "app.desktop"
    entry.write_text("[Desktop Entry]\nName=App\nIcon=old\nExec=app\n"
                     "[Desktop Action new]\nName=New\nIcon=action-icon\n")
    out = run_node(registry, TYPE, {"path": str(src), "sizes": "16",
                                    "shortcut": f'"{entry}"'})
    lines = entry.read_text().splitlines()
    assert lines[:2] == ["[Desktop Entry]", f"Icon={out['path']}"]
    assert "Icon=old" not in lines and "Icon=action-icon" in lines


def test_lnk_goes_through_wscript_shell_on_windows(registry, tmp_path, monkeypatch):
    import subprocess
    import sys

    src = write_png(tmp_path / "logo.png", 32, 32)
    lnk = tmp_path / "App.lnk"
    lnk.write_bytes(b"L\x00\x00\x00")
    calls = []

    def fake_run(argv, **kw):
        calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "run", fake_run)
    out = run_node(registry, TYPE, {"path": str(src), "sizes": "16",
                                    "shortcut": str(lnk)})
    argv, kw = calls[0]
    assert argv[0] == "powershell" and "CreateShortcut" in kw["input"]
    # paths travel as environment variables, never inside the script
    assert str(lnk) not in kw["input"]
    assert kw["env"]["FLOGRAPH_ICO_LNK"] == str(lnk)
    assert kw["env"]["FLOGRAPH_ICO_LOCATION"] == f"{out['path']},0"
    assert calls[1][0][0] == "ie4uinit.exe"


def test_lnk_failure_is_reported(registry, tmp_path, monkeypatch):
    import subprocess
    import sys

    src = write_png(tmp_path / "logo.png", 32, 32)
    lnk = tmp_path / "App.lnk"
    lnk.write_bytes(b"L\x00\x00\x00")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 1, "", "Access is denied.\nmore"))
    with pytest.raises(RuntimeError, match="Access is denied"):
        run_node(registry, TYPE, {"path": str(src), "sizes": "16",
                                  "shortcut": str(lnk)})


@pytest.mark.parametrize("name, content, message", [
    ("App.lnk", b"L", "only be updated on Windows"),
    ("notes.txt", b"x", "needs a .lnk"),
    ("Missing.url", None, "doesn't exist"),
    ("Broken.url", b"URL=https://example.com/\n", "no \\[InternetShortcut\\]"),
])
def test_bad_shortcut(registry, tmp_path, monkeypatch, name, content, message):
    import sys

    monkeypatch.setattr(sys, "platform", "linux")
    src = write_png(tmp_path / "logo.png", 32, 32)
    shortcut = tmp_path / name
    if content is not None:
        shortcut.write_bytes(content)
    with pytest.raises(ValueError, match=message):
        run_node(registry, TYPE, {"path": str(src), "sizes": "16",
                                  "shortcut": str(shortcut)})
    if "Broken" not in name:  # checked before any icon is written
        assert not (tmp_path / "logo.ico").exists()


def test_shortcut_keeps_its_byte_order_mark(registry, tmp_path):
    src = write_png(tmp_path / "logo.png", 32, 32)
    url = tmp_path / "Site.url"
    url.write_bytes(b"\xef\xbb\xbf[InternetShortcut]\nURL=https://example.com/\n")
    run_node(registry, TYPE, {"path": str(src), "sizes": "16",
                              "shortcut": str(url)})
    data = url.read_bytes()
    assert data.startswith(b"\xef\xbb\xbf[InternetShortcut]\nIconFile=")
    assert data.count(b"\xef\xbb\xbf") == 1
