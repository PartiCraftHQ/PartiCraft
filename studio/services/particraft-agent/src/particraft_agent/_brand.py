"""PartiCraft outlines shared by the standalone callback and desktop icon exporter."""

# Cubic contours fitted to the official 1485 x 381 lockup (the mark occupies
# its first 420 units). Each contour starts with M, continues with C, then Z.
# Extend the rear blade under the blue one to prevent a hairline at the join.
MAIN = (
    (120.5, 356.5),
    (71, 334, 24.5, 276, 24.5, 203),
    (24.5, 149, 58, 115.5, 112, 115.5),
    (163, 115.5, 231, 139, 232, 189),
    (219, 177, 205, 171, 185, 171),
    (146, 171, 120.5, 200, 120.5, 239),
)
REAR = (
    (330, 296),
    (310, 318, 274, 338.5, 237, 338.5),
    (204, 338.5, 177, 322, 167, 303),
    (162, 292, 172, 288, 183, 287),
    (246, 279, 301, 236, 312, 176),
    (346, 214, 358, 256, 330, 296),
)
BLUE = (
    (330, 296),
    (352, 261, 342, 217, 312, 176),
    (273, 126, 206, 74, 137, 74),
    (102, 74, 76, 87, 53, 109),
    (83, 59, 141, 24.5, 203, 24.5),
    (297, 24.5, 373.5, 99, 373.5, 191),
    (373.5, 231, 357, 269, 330, 296),
)
INK = "#212D39"
ACCENT = "#126AF0"
ICON_VIEWBOX = (-11, -19, 420, 420)
RIM = 9.5  # 11.6 px at 512
FAVICON_RIM = 14  # 0.8 px at 24


def _path(contour):
    return "M" + " C".join(" ".join(map(str, segment)) for segment in contour) + " Z"


_DARK_PATH = _path(MAIN) + _path(REAR)
_BLUE_PATH = _path(BLUE)


def sticker_svg(rim=RIM):
    box = " ".join(map(str, ICON_VIEWBOX))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{box}" role="img" aria-label="PartiCraft">'
        f'<path d="{_DARK_PATH}{_BLUE_PATH}" fill="white" stroke="white" '
        f'stroke-width="{2 * rim}" stroke-linejoin="round"/>'
        f'<path d="{_DARK_PATH}" fill="{INK}"/><path d="{_BLUE_PATH}" fill="{ACCENT}"/>'
        '</svg>'
    )


# Outlined lettering keeps the original counters and spacing without web fonts.
_WORDMARK = (
    "M429.5 122 H535 C599 122 600 224 535 224 H474 Q457 224 457 241 V280 H429.5 V240 "
    "C429.5 215 448 198 473 198 H534 C563 198 563 147.5 534 147.5 H429.5 Z "
    "M598.5 164.5 H669 C693 164.5 709.5 181 709.5 204 V280 H618 "
    "C571 280 571 208.5 619 208.5 H683.5 V205 Q683.5 189 666 189 H598.5 Z "
    "M683.5 232.5 H623 C607 232.5 607 256 623 256 H683.5 Z "
    "M725 280 V207 C725 183 744 164.5 767 164.5 H795 V189 H772 Q751.5 189 751.5 210 V280 Z "
    "M807.5 142.5 H834 V164.5 H870.5 V189 H834 V243 Q834 256 847 256 H870.5 V280 H841 "
    "C821 280 807.5 266 807.5 247 Z "
    "M896 122.5 H901 Q913 122.5 913 134.5 V139 Q913 150.5 901 150.5 H896 "
    "Q884.5 150.5 884.5 139 V134.5 Q884.5 122.5 896 122.5 Z M885.5 164.5 H912.5 V280 H885.5 Z "
    "M1089 122 V147.5 H1007 C943 147.5 943 254 1007 254 H1086 V280 H1003 "
    "C907 280 907 122 1003 122 Z "
    "M1100.5 280 V207 C1100.5 183 1119.5 164.5 1142.5 164.5 H1173.5 V189 H1148 "
    "Q1127.5 189 1127.5 210 V280 Z "
    "M1187.5 164.5 H1261 C1284 164.5 1301 181 1301 204 V280 H1209 "
    "C1162.5 280 1162.5 208.5 1210 208.5 H1274.5 V205 Q1274.5 189 1257.5 189 H1187.5 Z "
    "M1274.5 232.5 H1214 C1197.5 232.5 1197.5 256 1214 256 H1274.5 Z "
    "M1317.5 280 V155 Q1317.5 122 1351 122 H1379 V146 H1356 Q1343.5 146 1343.5 158 "
    "V164.5 H1380 V189 H1343.5 V280 Z "
    "M1396.5 142.5 H1423 V164.5 H1460.5 V189 H1423 V243 Q1423 256 1436 256 H1460.5 V280 H1430 "
    "C1410 280 1396.5 266 1396.5 247 Z"
)
LOGO_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" class="logo" viewBox="0 0 1485 381" '
    'role="img" aria-label="PartiCraft">'
    f'<path fill="var(--logo-ink)" d="{_DARK_PATH}"/>'
    f'<path fill="var(--logo-blue)" d="{_BLUE_PATH}"/>'
    f'<path fill="var(--logo-ink)" fill-rule="evenodd" d="{_WORDMARK}"/>'
    '</svg>'
)
FAVICON_SVG = sticker_svg(FAVICON_RIM).encode("ascii")
