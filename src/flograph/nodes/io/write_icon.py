"""Write Icon

Turn a picture into a Windows icon (.ico) holding every size Windows
asks for — 256, 128, 64, 48, 32, 24 and 16 pixels by default — so it
stays sharp in Explorer, on the taskbar and in a title bar. Point a
shortcut, an app or a folder at the file it writes.

The picture can be anything the Image node reads: PNG, JPEG, WebP, BMP,
GIF, SVG and more. Pick it in "Source image", or wire in an Image node (or
a path, a `data:` URI or base64 text) on the "source" port; a wired source
wins over the typed one. Leave "Icon file" empty and the icon is written
next to the source, with the same name and an .ico extension.

Start from a square picture of 256 pixels or more, with a transparent
background. "Shape" decides what happens to one that isn't square: pad it
with transparency, crop the middle, or stretch it. SVG is drawn at full
size before shrinking, so it stays crisp at every size.

Every size is stored as a classic 32-bit bitmap with its transparency
mask, the form every Windows icon reader accepts — including the shortcut
"Change Icon" picker, which can turn away icons whose images are stored
as PNG. The file is bigger for it (about 350 KB with every size), which
no icon user will notice.

**Apply to shortcut** puts the new icon on a shortcut as well, without the
Windows "Change Icon" picker (which can say a perfectly good icon "contains
no icons", depending on where it is kept). Pick the shortcut file:

  • a Windows `.lnk` — set through Windows' own WScript.Shell, the same way
    flograph's own desktop shortcut gets its icon (Windows only),
  • an internet shortcut `.url` — its IconFile line is rewritten,
  • a Linux `.desktop` launcher — its Icon line is rewritten.

The shortcut points at the icon file, so keep the icon where it was
written: somewhere short and local such as C:\\Icons, not a synced or
network folder. Windows caches icons by path and can keep showing the old
picture for a while; flograph asks it to refresh, and signing out and back
in always does.

Outputs the path of the written file, ready to wire into an Image node to
see the result.
"""
NODE = {
    "label": "Write Icon",
    "category": "IO",
    "version": "1.0",
    "inputs": [("source", "any",
                {"optional": True, "suggest": ["flograph.viz.image"]})],
    "outputs": [("path", "string")],
}
PARAMS = [
    {"name": "path", "type": "file_open", "label": "Source image",
     "default": "", "placeholder": "file path, data: URI, or base64"},
    {"name": "output", "type": "file_save", "label": "Icon file",
     "default": "", "placeholder": "empty = next to the source, as .ico"},
    {"name": "sizes", "type": "string", "label": "Sizes (px)",
     "default": "256, 128, 64, 48, 32, 24, 16",
     "placeholder": "comma-separated, 1-256"},
    {"name": "shape", "type": "choice", "label": "Shape",
     "options": ["Pad to square", "Crop to square", "Stretch"],
     "default": "Pad to square"},
    {"name": "shortcut", "type": "file_open", "label": "Apply to shortcut",
     "default": "", "placeholder": "optional: a .lnk, .url or .desktop file"},
]

SHORTCUT_KINDS = (".lnk", ".url", ".desktop")

# One icon image holds at most 256x256: the size table stores each side in
# a single byte, where 0 stands for 256.
MAX_SIDE = 256


def parse_sizes(text):
    """The requested sizes, largest first, without repeats."""
    sizes = set()
    for part in str(text or "").replace(";", ",").split(","):
        part = part.strip().lower().removesuffix("px").strip()
        if not part:
            continue
        try:
            side = int(part)
        except ValueError:
            raise ValueError(f"'{part}' is not a size — list whole numbers "
                             f"like 256, 48, 32, 16") from None
        if not 1 <= side <= MAX_SIDE:
            raise ValueError(f"icon sizes run from 1 to {MAX_SIDE} pixels "
                             f"(got {side})")
        sizes.add(side)
    if not sizes:
        raise ValueError("no sizes given — list them like 256, 48, 32, 16")
    return sorted(sizes, reverse=True)


def read_source(source, typed):
    """(bytes, path-or-None) of the picture to convert."""
    from flograph.core.images import resolve_source

    if isinstance(source, dict):  # an Image node's output
        data = source.get("bytes")
        if not data:
            raise ValueError("the wired image carries no picture data")
        return bytes(data), source.get("path")
    if isinstance(source, (bytes, bytearray)):
        return bytes(source), None
    raw = str(source if source else typed or "")
    data, _mime, path = resolve_source(raw)
    return data, path


def decode(data, largest):
    """`data` as a premultiplied-ARGB QImage. A scalable source (SVG) is
    drawn so its longest side is `largest`, not at its tiny nominal size."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QImage, QImageReader

    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer)
    if bytes(reader.format()).lower() in (b"svg", b"svgz"):
        size = reader.size()
        if size.isValid() and size.width() > 0 and size.height() > 0:
            scale = largest / max(size.width(), size.height())
            reader.setScaledSize(size * scale)
    image = reader.read()
    if image.isNull():
        raise ValueError(f"could not read the source as a picture "
                         f"({reader.errorString()})")
    return image.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def fit(image, side, shape):
    """`image` scaled into a `side` x `side` square."""
    from PySide6.QtCore import Qt

    smooth = Qt.SmoothTransformation
    if shape == "Stretch":
        return image.scaled(side, side, Qt.IgnoreAspectRatio, smooth)
    if shape == "Crop to square":
        scaled = image.scaled(side, side, Qt.KeepAspectRatioByExpanding, smooth)
        return scaled.copy((scaled.width() - side) // 2,
                           (scaled.height() - side) // 2, side, side)
    # Pad: copy() fills anything outside the picture with 0, which in a
    # premultiplied format is fully transparent.
    scaled = image.scaled(side, side, Qt.KeepAspectRatio, smooth)
    return scaled.copy(-((side - scaled.width()) // 2),
                       -((side - scaled.height()) // 2), side, side)


def to_bitmap(square):
    """One icon image in classic form: a BITMAPINFOHEADER whose height is
    doubled, bottom-up BGRA pixels, then a 1-bit mask (set = transparent)."""
    import struct

    from PySide6.QtGui import QImage

    side = square.width()
    # RGBA8888 is R,G,B,A in memory on every platform; ARGB32 is not.
    rgba = square.convertToFormat(QImage.Format_RGBA8888)
    stride = rgba.bytesPerLine()
    raw = bytes(rgba.constBits())[:stride * side]

    row_bytes = side * 4
    pixels = bytearray()
    for y in range(side - 1, -1, -1):
        pixels += raw[y * stride:y * stride + row_bytes]
    pixels[0::4], pixels[2::4] = pixels[2::4], pixels[0::4]  # RGBA -> BGRA

    mask_row = (side + 31) // 32 * 4
    mask = bytearray(mask_row * side)
    for row in range(side):  # bottom-up, like the pixels
        alpha = pixels[row * row_bytes + 3:(row + 1) * row_bytes:4]
        base = row * mask_row
        for x, a in enumerate(alpha):
            if a == 0:
                mask[base + (x >> 3)] |= 0x80 >> (x & 7)

    header = struct.pack("<IiiHHIIiiII", 40, side, side * 2, 1, 32, 0,
                         len(pixels) + len(mask), 0, 0, 0, 0)
    return header + bytes(pixels) + bytes(mask)


def build_ico(images):
    """The .ico file for `images`, a list of (side, bitmap bytes)."""
    import struct

    out = bytearray(struct.pack("<HHH", 0, 1, len(images)))
    offset = 6 + 16 * len(images)
    for side, data in images:
        dim = 0 if side >= MAX_SIDE else side
        out += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32,
                           len(data), offset)
        offset += len(data)
    for _side, data in images:
        out += data
    return bytes(out)


def output_path(typed, source_path):
    import os

    typed = str(typed or "").strip()
    if typed:
        path = os.path.expanduser(typed)
        if not os.path.splitext(path)[1]:
            path += ".ico"
        return os.path.abspath(path)
    if not source_path:
        raise ValueError("no icon file set — choose one in 'Icon file' "
                         "(it can only default to the source's folder when "
                         "the source is a file)")
    path = os.path.splitext(os.path.abspath(source_path))[0] + ".ico"
    if os.path.abspath(source_path) == path:
        raise ValueError("the source is already an .ico — choose a different "
                         "'Icon file' so it isn't overwritten")
    return path


def check_shortcut(typed):
    """The shortcut to update, or None. Checked before the icon is written,
    so a mistyped shortcut doesn't leave a half-finished job behind."""
    import os
    import sys

    typed = str(typed or "").strip().strip('"')
    if not typed:
        return None
    path = os.path.abspath(os.path.expanduser(typed))
    kind = os.path.splitext(path)[1].lower()
    if kind not in SHORTCUT_KINDS:
        raise ValueError(f"'Apply to shortcut' needs a .lnk, .url or .desktop "
                         f"file, not {os.path.basename(path)}")
    if not os.path.isfile(path):
        raise ValueError(f"the shortcut doesn't exist: {path}")
    if kind == ".lnk" and sys.platform != "win32":
        raise ValueError("a .lnk shortcut can only be updated on Windows")
    return path


# WScript.Shell is the only way to edit a .lnk without a dependency; it is
# how flograph's own desktop shortcut gets its icon (ui/desktop_shortcut.py).
# CreateShortcut on an existing file loads it, so only the icon changes.
# Paths travel in environment variables, never pasted into the script, so
# no quote or $ in a path can change what the script does.
PS_SET_ICON = r"""
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($env:FLOGRAPH_ICO_LNK)
$link.IconLocation = $env:FLOGRAPH_ICO_LOCATION
$link.Save()
"""


def set_lnk_icon(shortcut, icon):
    import os
    import subprocess

    env = dict(os.environ)
    # "path,index" is the documented form; a bare path can be turned away
    env.update({"FLOGRAPH_ICO_LNK": shortcut,
                "FLOGRAPH_ICO_LOCATION": f"{icon},0"})
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive",
         "-ExecutionPolicy", "Bypass", "-Command", "-"],
        input=PS_SET_ICON, env=env, capture_output=True, text=True,
        timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        raise RuntimeError("Windows wouldn't update the shortcut"
                           + (f": {detail[0]}" if detail else ""))


def set_ini_icon(shortcut, section, lines_for_icon, drop):
    """Rewrite the icon lines in one [section] of an INI-style shortcut
    (.url or .desktop), leaving every other line as it was."""
    with open(shortcut, "rb") as f:
        raw = f.read()
    # Write back the way it was read: a BOM only if it had one, and the
    # old Windows code page for a .url saved by something that predates UTF-8.
    bom = raw.startswith(b"\xef\xbb\xbf")
    if bom:
        raw = raw[3:]
    for encoding in ("utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    newline = "\r\n" if "\r\n" in text else "\n"
    out, found, inside = [], False, False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            inside = stripped.lower() == section.lower()
            out.append(line)
            if inside and not found:
                out.extend(lines_for_icon)
                found = True
            continue
        if inside and stripped.split("=", 1)[0].strip() in drop:
            continue
        out.append(line)
    if not found:
        raise ValueError(f"{shortcut} has no {section} section, so it "
                         f"isn't a shortcut this node knows how to edit")
    body = newline.join(out) + newline
    with open(shortcut, "wb") as f:
        f.write((b"\xef\xbb\xbf" if bom else b"") + body.encode(encoding))


def apply_to_shortcut(shortcut, icon):
    import os
    import subprocess
    import sys

    kind = os.path.splitext(shortcut)[1].lower()
    if kind == ".lnk":
        set_lnk_icon(shortcut, icon)
    elif kind == ".url":
        set_ini_icon(shortcut, "[InternetShortcut]",
                     [f"IconFile={icon}", "IconIndex=0"],
                     drop={"IconFile", "IconIndex"})
    else:
        set_ini_icon(shortcut, "[Desktop Entry]", [f"Icon={icon}"],
                     drop={"Icon"})
    if sys.platform == "win32":
        # best-effort nudge to Explorer's icon cache
        try:
            subprocess.run(["ie4uinit.exe", "-show"], timeout=15,
                           capture_output=True,
                           creationflags=getattr(subprocess,
                                                 "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            pass


def run(ctx, source=None):
    import os
    import threading

    p = ctx.params
    sizes = parse_sizes(p.get("sizes"))
    data, source_path = read_source(source, p.get("path"))
    out = output_path(p.get("output"), source_path)
    shortcut = check_shortcut(p.get("shortcut"))

    image = decode(data, sizes[0])
    shape = p.get("shape") or "Pad to square"
    # The side that gets scaled to the full icon size: the short one when
    # cropping, the long one otherwise.
    sides = (image.width(), image.height())
    fitted = min(sides) if shape == "Crop to square" else max(sides)
    if fitted < sizes[0]:
        ctx.log(f"the source is only {image.width()}x{image.height()}; the "
                f"{sizes[0]}px image is enlarged and will look soft")

    images = []
    for i, side in enumerate(sizes):
        ctx.check_cancelled()
        images.append((side, to_bitmap(fit(image, side, shape))))
        ctx.progress((i + 1) / len(sizes))

    # Write beside the target and swap it in, so a failed run never leaves
    # a half-written icon where a shortcut expects a whole one.
    folder = os.path.dirname(out) or "."
    if not os.path.isdir(folder):
        raise ValueError(f"the folder for the icon doesn't exist: {folder}")
    # Not mkstemp: it creates the file private (0600), and the icon would
    # keep that. A plain open() gets the user's normal permissions.
    tmp = f"{out}.{os.getpid()}.{threading.get_ident()}.part"
    try:
        with open(tmp, "wb") as f:
            f.write(build_ico(images))
        os.replace(tmp, out)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise

    ctx.log(f"wrote {out}: {', '.join(str(s) for s in sizes)} px, "
            f"{os.path.getsize(out):,} bytes")
    if shortcut:
        apply_to_shortcut(shortcut, out)
        ctx.log(f"set the icon on {shortcut}")
    return {"path": out}
