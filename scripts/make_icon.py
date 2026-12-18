"""Systempflege-Icon: weinrote Kachel mit weißem S, Logo mit Schriftzug."""
import sys
import cairocffi as cairo

WINE_TOP, WINE_BOTTOM = (0.62, 0.13, 0.24), (0.40, 0.05, 0.14)   # #9E213D -> #660D24


def rounded(ctx, x, y, w, h, r):
    ctx.new_sub_path()
    ctx.arc(x + w - r, y + r, r, -1.5708, 0)
    ctx.arc(x + w - r, y + h - r, r, 0, 1.5708)
    ctx.arc(x + r, y + h - r, r, 1.5708, 3.1416)
    ctx.arc(x + r, y + r, r, 3.1416, 4.7124)
    ctx.close_path()


def tile(ctx, x, y, size):
    pad = size * 0.04
    s = size - 2 * pad
    rounded(ctx, x + pad, y + pad, s, s, s * 0.22)
    grad = cairo.LinearGradient(0, y + pad, 0, y + pad + s)
    grad.add_color_stop_rgb(0, *WINE_TOP)
    grad.add_color_stop_rgb(1, *WINE_BOTTOM)
    ctx.set_source(grad)
    ctx.fill_preserve()
    ctx.set_source_rgba(1, 1, 1, 0.10)  # feiner Lichtrand
    ctx.set_line_width(size * 0.012)
    ctx.stroke()
    # S, optisch zentriert
    ctx.select_font_face("Inter", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    ctx.set_font_size(s * 0.78)
    xb, yb, w, h, _, _ = ctx.text_extents("S")
    ctx.move_to(x + size / 2 - (xb + w / 2), y + size / 2 - (yb + h / 2))
    ctx.set_source_rgb(1, 1, 1)
    ctx.show_text("S")


def icon(path, size):
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    ctx = cairo.Context(surf)
    tile(ctx, 0, 0, size)
    surf.write_to_png(path)


def logo(path, height, dark=False):
    ctx0 = cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1))
    ctx0.select_font_face("Inter", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    ctx0.set_font_size(height * 0.5)
    xb, yb, w, h, adv, _ = ctx0.text_extents("Systempflege")
    width = int(height * 1.25 + adv + height * 0.1)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    ctx = cairo.Context(surf)
    tile(ctx, 0, 0, height)
    ctx.select_font_face("Inter", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    ctx.set_font_size(height * 0.5)
    ctx.move_to(height * 1.2, height / 2 - (yb + h / 2))
    ctx.set_source_rgb(*((0.93, 0.93, 0.93) if dark else (0.13, 0.13, 0.15)))
    ctx.show_text("Systempflege")
    surf.write_to_png(path)


out = sys.argv[1]
icon(f"{out}/icon.png", 256)
icon(f"{out}/icon@2x.png", 512)
logo(f"{out}/logo.png", 128)
logo(f"{out}/logo@2x.png", 256)
logo(f"{out}/dark_logo.png", 128, dark=True)
logo(f"{out}/dark_logo@2x.png", 256, dark=True)
