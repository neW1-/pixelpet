"""Generate role-specific Hermes pixel pets with HAL-compatible sprite framing."""
import json
from pathlib import Path
from PIL import Image, ImageDraw
from generate_builtin_hal import draw_status_badge

ROOT = Path(__file__).resolve().parents[1] / "assets/pets"
# 11x11 silhouettes. Eyes are animated independently of the role's equipment.
DESIGNS = {
    "hermes": ("#b1e0e7", []),  # Drawn at native resolution below.
    "orchestrator": ("#bb79f5", [".....#.....", "..#..#..#..", "..#######..", ".#########.", ".#.......#.", ".#.o...o.#.", ".#.......#.", ".#########.", "...#.#.#...", "..#######..", "..#..#..#.."]),
    "engineer": ("#ff913f", ["...#####...", "..#######..", ".#########.", "###########", "..#.....#..", "..#.o.o.#..", "..#.....#..", "...#####...", ".#..###..#.", "##.#####.##", ".#########."]),
    "researcher": ("#4bd9ee", ["....###....", "...#####...", "..#######..", ".#.......#.", ".#..ooo..#.", ".#..o.o..#.", ".#..ooo..#.", "..#######..", "....#..#...", "...###..##.", "..#####..#."]),
    "analyst": ("#75dc70", ["..#######..", ".#########.", ".#.......#.", ".#.o...o.#.", ".#.......#.", ".#########.", "...#...#...", ".#.#.#.#.#.", ".#.#.#.#.#.", ".#.#.#.#.#.", ".#########."]),
    "reviewer": ("#559ffa", ["....###....", "..#######..", ".#########.", ".#.......#.", ".#.o...o.#.", ".#.......#.", "..#.....#..", "..##...##..", "...##.##...", "....###....", ".....#....."]),
    "writer": ("#f3e5b3", ["#.........#", "##.......##", ".#########.", ".#ooo.ooo#.", ".#o.o.o.o#.", ".#ooo.ooo#.", "..#..#..#..", "..#######..", ".##.###.##.", ".##.###.##.", "...#...#..."]),
    "bills": ("#24d9a1", ["...#####...", "..#######..", "..#######..", "..#.....#..", "..#.o.o.#..", "..#.....#..", "..#######..", "...#####...", "..#.#.#.#..", "..#.#.#.#..", "..#######.."]),
}
STATES = ("idle", "working", "needs_input", "permission_required", "done", "failed_offline")
ACCENTS = {"idle": "#335565", "working": "#59ddfa", "needs_input": "#559aff", "permission_required": "#ffac30", "done": "#55f277", "failed_offline": "#f33d44"}


def nous_girl(step, status):
    """The Hermes icon's dark bob, swept highlights and side-facing portrait."""
    image = Image.new("RGB", (22, 22))
    draw = ImageDraw.Draw(image)
    hair = "#303946"
    shadow = "#171e28"
    shine = "#9caec2"
    skin = "#f3d7bd"
    shade = "#c88d86"
    draw.polygon([(3, 5), (5, 2), (9, 0), (15, 0), (19, 3), (21, 8),
                  (21, 17), (20, 20), (17, 21), (2, 20), (0, 17), (2, 14)], fill=hair)
    draw.polygon([(14, 2), (18, 4), (19, 10), (18, 17), (19, 20),
                  (15, 19), (13, 14), (14, 7)], fill=shadow)
    draw.polygon([(5, 7), (10, 5), (14, 6), (15, 9), (13, 13), (11, 15),
                  (12, 17), (10, 19), (7, 17), (7, 15), (5, 14),
                  (4, 12), (2, 12), (4, 10)], fill=skin)
    draw.line([(4, 13), (6, 14), (7, 14)], fill=shade)
    draw.point((4, 12), fill="#a16b68")
    draw.line([(5, 12), (6, 12)], fill="#80555e")
    draw.line([(5, 8), (7, 7), (9, 8)], fill=shadow)
    if step == 3:
        draw.line((5, 9, 9, 9), fill=shadow)
    else:
        draw.rectangle((6, 9, 8, 10), fill="#f3f5f2")
        draw.line((7, 9, 7, 10), fill="#4a8796")
        draw.point((6, 9), fill=shadow)
    draw.polygon([(4, 5), (6, 3), (9, 2), (13, 3), (15, 5), (14, 11),
                  (11, 7), (10, 6), (8, 7), (7, 6), (5, 7), (3, 9)], fill=hair)
    draw.line([(5, 4), (7, 3), (9, 3), (11, 4), (13, 4)], fill=shine)
    draw.line([(13, 1), (16, 2), (18, 5), (19, 9)], fill=shine)
    draw.line([(3, 15), (2, 17), (4, 19), (6, 19)], fill="#657485")
    draw.polygon([(7, 18), (10, 16), (12, 16), (16, 18), (18, 21), (6, 21)], fill="#e1e9ed")
    draw.line([(10, 17), (10, 20), (8, 21)], fill="#859cad")
    draw.line([(15, 16), (14, 19), (15, 21)], fill=hair)
    if status == "failed_offline":
        draw.line((5, 9, 9, 9), fill="#f33d44")
    return image


def sprite(role, status, step):
    color, rows = DESIGNS[role]
    image = Image.new("RGB", (32, 32))
    if role == "hermes":
        image.paste(nous_girl(step, status), (10, 10))
    draw = ImageDraw.Draw(image)
    for y, row in enumerate(rows):
        for x, pixel in enumerate(row):
            if pixel == ".":
                continue
            fill = color if pixel == "#" else ("#13252d" if step == 3 else "#ffffff")
            if status == "failed_offline":
                fill = "#683039" if pixel == "#" else "#f33d44"
            draw.rectangle((10 + 2*x, 10 + 2*y, 11 + 2*x, 11 + 2*y), fill=fill)
    points = ((10, 9), (20, 9), (31, 9), (31, 31), (20, 31), (10, 31))
    for index, point in enumerate(points):
        if index == step % len(points) or status in ("done", "permission_required"):
            draw.point(point, fill=ACCENTS[status])
    draw_status_badge(draw, status, step)
    return image


def main():
    for role in DESIGNS:
        pet_id = "hermes-" + role
        root = ROOT / pet_id
        (root / "gifs").mkdir(parents=True, exist_ok=True)
        for status in STATES:
            frames = [sprite(role, status, step) for step in range(6)]
            frames[0].save(root / "gifs" / (status + ".gif"), save_all=True,
                           append_images=frames[1:], duration=160 if status == "working" else 260,
                           loop=0, disposal=2)
        (root / "pet.json").write_text(json.dumps({"id": pet_id, "display_name": role.title(),
            "size": [32, 32], "states": {status: f"gifs/{status}.gif" for status in STATES}}, indent=2) + "\n")


if __name__ == "__main__":
    main()
