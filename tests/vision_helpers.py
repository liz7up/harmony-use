import io

from harmony_use.models import CoordinateMapper, Rect, Screenshot, UIElement, UITree
from tests.mock_transport import MockTransport


def image_bytes(color=(255, 255, 255), size=(320, 200), marker=None):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return b"not-an-image"
    image = Image.new("RGB", size, color)
    if marker:
        draw = ImageDraw.Draw(image)
        draw.rectangle(marker, fill=(0, 0, 0))
    out = io.BytesIO()
    image.save(out, "JPEG")
    return out.getvalue()


def make_shot(data=None):
    data = data or image_bytes()
    return Screenshot(
        data=data,
        media_type="image/jpeg",
        width=320,
        height=200,
        physical_width=3200,
        physical_height=2000,
        display_id=0,
        mapper=CoordinateMapper(3200, 2000, 320, 200),
    )


def make_tree():
    elements = [
        UIElement(
            1,
            "Button",
            "OK",
            "",
            "",
            "ok",
            Rect(100, 100, 200, 80),
            True,
            False,
            False,
            False,
            False,
            True,
            False,
            False,
        ),
        UIElement(
            2,
            "TextInput",
            "",
            "",
            "Name",
            "input",
            Rect(400, 100, 300, 80),
            True,
            False,
            False,
            False,
            False,
            True,
            False,
            False,
        ),
        UIElement(
            3,
            "Text",
            "Hello",
            "",
            "",
            "",
            Rect(100, 300, 200, 50),
            False,
            False,
            False,
            False,
            False,
            True,
            False,
            False,
        ),
    ]
    return UITree(elements, "com.example", 0, 10)


class ValidImageTransport(MockTransport):
    def recv_file(self, remote_path, local_path, timeout=30.0):
        self.calls.append(["file", "recv", remote_path, local_path])
        if "hu_shot" in remote_path:
            with open(local_path, "wb") as file:
                file.write(image_bytes(size=(3120, 2080)))
        else:
            super().recv_file(remote_path, local_path, timeout)
