"""The app icon: a dancer on a violet tile, with an optional status dot."""
from PIL import Image, ImageDraw


def make_icon(status=None, size=256):
    s = 1024  # draw large, then shrink for smooth edges
    ramp = Image.linear_gradient("L").resize((s, s))
    tile = Image.composite(Image.new("RGBA", (s, s), "#4b1fa6"),
                           Image.new("RGBA", (s, s), "#e8388a"), ramp)
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, s - 1, s - 1), radius=230, fill=255)
    image = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    image.paste(tile, mask=mask)
    draw = ImageDraw.Draw(image)

    def limb(*points, width=104):
        draw.line(points, fill="white", width=width, joint="curve")
        r = width / 2
        for x, y in (points[0], points[-1]):
            draw.ellipse((x - r, y - r, x + r, y + r), fill="white")

    draw.ellipse((466, 104, 650, 288), fill="white")        # head
    limb((530, 370), (475, 600), width=150)                 # body
    limb((530, 380), (700, 355), (800, 180))                # raised arm
    limb((520, 390), (350, 470), (210, 380))                # other arm
    limb((475, 600), (350, 735), (290, 900))                # standing leg
    limb((485, 600), (660, 700), (840, 650))                # kicking leg

    if status:
        draw.ellipse((610, 610, 1024, 1024), fill="white")
        draw.ellipse((650, 650, 984, 984), fill=status)
    return image.resize((size, size), Image.LANCZOS)
