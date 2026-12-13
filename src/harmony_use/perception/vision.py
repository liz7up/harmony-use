"""Optional Pillow-based visual grounding and image comparison helpers."""

from __future__ import annotations

import io
from typing import Optional

from harmony_use.errors import HarmonyUseError, ValidationError
from harmony_use.models import AnnotatedScreenshot, CoordinateMapper, Screenshot, UITree

INTERACTIVE_TYPES = {
    "Button",
    "TextInput",
    "TextArea",
    "Search",
    "Toggle",
    "Checkbox",
    "Radio",
    "Slider",
    "TabBar",
    "MenuItem",
    "ListItem",
    "Select",
    "Link",
    "Switch",
    "Web",
    "Menu",
    "Navigation",
}
TEXT_INPUT_TYPES = {"TextInput", "TextArea", "Search"}
PILLOW_HINT = (
    "Pillow is required for this vision operation; install with: "
    "pip install 'harmony-use[vision]'"
)


def _require_pillow():
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise HarmonyUseError(PILLOW_HINT) from exc
    return Image, ImageDraw, ImageFont


def _load_font(ImageFont, size=14):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _element_color(element):
    if element.element_type in TEXT_INPUT_TYPES:
        return "#1E88E5"
    if (
        element.clickable
        or element.long_clickable
        or element.checkable
        or element.element_type in INTERACTIVE_TYPES
    ):
        return "#E53935"
    return "#00897B"


def _encode(image, fmt):
    fmt = fmt.lower()
    if fmt == "jpg":
        fmt = "jpeg"
    if fmt not in {"jpeg", "png"}:
        raise ValidationError("fmt must be jpeg or png")
    output = io.BytesIO()
    if fmt == "jpeg":
        image.save(output, "JPEG", quality=85)
        media_type = "image/jpeg"
    else:
        image.save(output, "PNG")
        media_type = "image/png"
    return output.getvalue(), media_type


def annotate_screenshot(
    screenshot: Screenshot,
    ui_tree: UITree,
    max_elements: int = 80,
    only_interactive: bool = False,
    fmt: str = "jpeg",
) -> AnnotatedScreenshot:
    """Draw numbered element boxes on a screenshot and return the annotated image."""
    Image, ImageDraw, ImageFont = _require_pillow()
    image = Image.open(io.BytesIO(screenshot.data)).convert("RGB")
    draw = ImageDraw.Draw(image)
    font = _load_font(ImageFont, 14)
    img_w, img_h = image.size
    elements = []
    for element in ui_tree.elements:
        if only_interactive and not (
            element.clickable
            or element.long_clickable
            or element.scrollable
            or element.checkable
            or element.element_type in INTERACTIVE_TYPES
        ):
            continue
        elements.append(element)
        if len(elements) >= max_elements:
            break

    drawn_refs = []
    for element in elements:
        rect = element.bounds
        x1, y1 = screenshot.mapper.to_logical(rect.x, rect.y)
        x2, y2 = screenshot.mapper.to_logical(rect.x2, rect.y2)
        x1, x2 = sorted((max(0, x1), min(img_w - 1, x2)))
        y1, y2 = sorted((max(0, y1), min(img_h - 1, y2)))
        if x2 - x1 < 2 or y2 - y1 < 2:
            continue
        color = _element_color(element)
        draw.rectangle((x1, y1, x2, y2), outline=color, width=2)
        label = str(element.ref)
        try:
            bbox = draw.textbbox((0, 0), label, font=font)
            text_w, text_h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        except Exception:
            text_w, text_h = 8 * len(label), 12
        badge_w = text_w + 8
        badge_h = text_h + 6
        bx = max(0, min(img_w - badge_w, x1))
        by = max(0, min(img_h - badge_h, y1))
        draw.rectangle((bx, by, bx + badge_w, by + badge_h), fill=color)
        draw.text((bx + 4, by + 3), label, fill="white", font=font)
        drawn_refs.append(element.ref)

    data, media_type = _encode(image, fmt)
    annotated = Screenshot(
        data=data,
        media_type=media_type,
        width=img_w,
        height=img_h,
        physical_width=screenshot.physical_width,
        physical_height=screenshot.physical_height,
        display_id=screenshot.display_id,
        mapper=screenshot.mapper,
    )
    return AnnotatedScreenshot(annotated, ui_tree, drawn_refs)


def _validate_dimension(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValidationError(f"{name} must be a positive integer")
    return value


def crop_screenshot(
    screenshot: Screenshot,
    x: int,
    y: int,
    width: int,
    height: int,
    coord_space: str = "screenshot",
    max_width: Optional[int] = 1280,
    fmt: str = "jpeg",
) -> Screenshot:
    """Crop a screenshot while preserving an offset-aware coordinate mapper."""
    Image, _, _ = _require_pillow()
    _validate_dimension(width, "width")
    _validate_dimension(height, "height")
    if max_width is not None:
        _validate_dimension(max_width, "max_width")
    if coord_space not in {"screenshot", "logical", "physical"}:
        raise ValidationError("coord_space must be screenshot, logical, or physical")
    image = Image.open(io.BytesIO(screenshot.data)).convert("RGB")
    img_w, img_h = image.size
    mapper = screenshot.mapper

    def logical_point(px, py):
        return (
            int(round((px - mapper.offset_x) / mapper.scale_x)),
            int(round((py - mapper.offset_y) / mapper.scale_y)),
        )

    def physical_point(lx, ly):
        return (
            mapper.offset_x + int(round(lx * mapper.scale_x)),
            mapper.offset_y + int(round(ly * mapper.scale_y)),
        )

    if coord_space in {"screenshot", "logical"}:
        sx1 = max(0, min(img_w, int(x)))
        sy1 = max(0, min(img_h, int(y)))
        sx2 = max(0, min(img_w, int(x) + width))
        sy2 = max(0, min(img_h, int(y) + height))
        phys_x, phys_y = physical_point(sx1, sy1)
        phys_x2, phys_y2 = physical_point(sx2, sy2)
    else:
        phys_x, phys_y = int(x), int(y)
        phys_x2, phys_y2 = int(x) + width, int(y) + height
        sx1f, sy1f = logical_point(phys_x, phys_y)
        sx2f, sy2f = logical_point(phys_x2, phys_y2)
        sx1 = max(0, min(img_w, sx1f))
        sy1 = max(0, min(img_h, sy1f))
        sx2 = max(0, min(img_w, sx2f))
        sy2 = max(0, min(img_h, sy2f))
    phys_x, phys_y = physical_point(sx1, sy1)
    phys_x2, phys_y2 = physical_point(sx2, sy2)
    if sx2 <= sx1 or sy2 <= sy1:
        raise ValidationError("crop region is outside the screenshot")
    phys_w = max(1, abs(phys_x2 - phys_x))
    phys_h = max(1, abs(phys_y2 - phys_y))
    cropped = image.crop((sx1, sy1, sx2, sy2))
    out_w, out_h = cropped.size
    if max_width is not None and out_w > max_width:
        scale = max_width / out_w
        out_w = max_width
        out_h = max(1, int(round(out_h * scale)))
        cropped = cropped.resize((out_w, out_h), Image.Resampling.LANCZOS)
    mapper = CoordinateMapper(
        physical_width=phys_w,
        physical_height=phys_h,
        logical_width=out_w,
        logical_height=out_h,
        offset_x=phys_x,
        offset_y=phys_y,
    )
    data, media_type = _encode(cropped, fmt)
    return Screenshot(
        data=data,
        media_type=media_type,
        width=out_w,
        height=out_h,
        physical_width=phys_w,
        physical_height=phys_h,
        display_id=screenshot.display_id,
        mapper=mapper,
    )


def compute_image_diff(before: bytes, after: bytes, pixel_delta: int = 10) -> float:
    """Return normalized changed-pixel ratio, falling back to byte identity."""
    try:
        from PIL import Image
    except ImportError:
        return 0.0 if before == after else 1.0
    try:
        first = Image.open(io.BytesIO(before)).convert("L").resize((160, 106))
        second = Image.open(io.BytesIO(after)).convert("L").resize((160, 106))
    except Exception:
        return 0.0 if before == after else 1.0
    # Both images are 8-bit grayscale, so each byte is a pixel.
    pa = first.tobytes()
    pb = second.tobytes()
    changed = sum(1 for a, b in zip(pa, pb) if abs(a - b) > pixel_delta)
    return changed / len(pa) if pa else 0.0
