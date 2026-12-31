#!/usr/bin/env python3
"""Render every map the sections walk to a PNG, straight from the decomp.

No wiki screenshots and no external imaging library: the layouts (map.bin),
tilesets (tiles.png), palettes (JASC .pal) and metatile definitions
(metatiles.bin) are read from pokefirered and composed exactly the way the
GBA does it — two layers of 8x8 tiles per 16x16 metatile, primary tileset
below 640, secondary above, palettes 0-6 primary and 7-12 secondary.

Also drops every trainer's standing tile (from the maps' object events, the
same join route_order.py walks) into the index, so the page can pin each
trainer battle onto the ground it happens on.

Outputs:
    data/mapart/<MapName>.png       one image per map, 16 px per metatile
    data/mapart/index.json          {"maps": {name: {w, h}}, "trainers": {...}}

Incremental: an existing PNG is only re-rendered with --force.
"""
import json, os, re, struct, sys, zlib, functools, collections
import build_graph as G
import route_order as R
from decomp_paths import decomp_path, DecompPathError

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
ART = os.path.join(OUT, "mapart")
REPO = G.REPO

def _decomp(path):
    """A path the decomp supplied (layout blockdata, INCBIN, tileset dir), held
    inside the checkout so a tampered one cannot leak outside bytes into a PNG."""
    return decomp_path(path, REPO)

# FRLG fieldmap constants (include/fieldmap.h)
NUM_TILES_IN_PRIMARY = 640
NUM_METATILES_IN_PRIMARY = 640
NUM_PALS_IN_PRIMARY = 7
NUM_PALS_TOTAL = 13

# ------------------------------------------------------------------ PNG codec
# The tileset sheets are plain indexed PNGs (4bpp, no interlace); zlib is in
# the stdlib, so a reader/writer here keeps the whole pipeline dependency-free.
def read_indexed_png(path):
    """-> (width, height, flat list of palette indices)."""
    d = open(path, "rb").read()
    assert d[:8] == b"\x89PNG\r\n\x1a\n", path
    pos, w, h, depth, idat = 8, 0, 0, 0, b""
    while pos < len(d):
        ln, typ = struct.unpack(">I4s", d[pos:pos + 8])
        body = d[pos + 8:pos + 8 + ln]
        if typ == b"IHDR":
            w, h, depth, ctype, _, _, inter = struct.unpack(">IIBBBBB", body)
            assert ctype == 3 and inter == 0, f"{path}: not plain indexed"
        elif typ == b"IDAT":
            idat += body
        pos += 12 + ln
    raw = zlib.decompress(idat)
    stride = (w * depth + 7) // 8
    px, prev = [], bytearray(stride)
    for y in range(h):
        f = raw[y * (stride + 1)]
        row = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for x in range(stride):
            a = row[x - 1] if x else 0
            b = prev[x]
            c = prev[x - 1] if x else 0
            if f == 1:   row[x] = (row[x] + a) & 0xFF
            elif f == 2: row[x] = (row[x] + b) & 0xFF
            elif f == 3: row[x] = (row[x] + (a + b) // 2) & 0xFF
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                row[x] = (row[x] + (a if pa <= pb and pa <= pc
                                    else b if pb <= pc else c)) & 0xFF
        prev = row
        if depth == 8:
            px.extend(row[:w])
        else:                                   # 4bpp, high nibble first
            for x in range(w):
                byte = row[x >> 1]
                px.append(byte >> 4 if x % 2 == 0 else byte & 0xF)
    return w, h, px

def write_indexed_png(path, w, h, pixels, palette, transparent0=False):
    """pixels: flat palette indices; palette: [(r,g,b), ...]. With
    transparent0, palette entry 0 renders fully transparent (sprites)."""
    def chunk(typ, body):
        return (struct.pack(">I", len(body)) + typ + body
                + struct.pack(">I", zlib.crc32(typ + body)))
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw.extend(pixels[y * w:(y + 1) * w])
    plte = b"".join(bytes(c) for c in palette)
    out = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 3, 0, 0, 0))
           + chunk(b"PLTE", plte))
    if transparent0:
        out += chunk(b"tRNS", b"\x00")
    out += (chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + chunk(b"IEND", b""))
    open(path, "wb").write(out)

# ------------------------------------------------------------------ tilesets
# A tileset header does not have to own its graphics: gTileset_SilphCo keeps
# its own metatiles but points .tiles and .palettes at Condominiums'. So the
# lookup follows the symbols in headers.h rather than assuming one directory.
def _headers():
    txt = open(f"{REPO}/src/data/tilesets/headers.h").read()
    out = {}
    for m in re.finditer(
            r"const struct Tileset (gTileset_\w+)\s*=\s*\{(.*?)\};", txt, re.S):
        body = m.group(2)
        f = lambda k: re.search(rf"\.{k} = g\w+?_(\w+)", body).group(1)
        out[m.group(1)] = {"tiles": f("tiles"), "palettes": f("palettes"),
                           "metatiles": f("metatiles")}
    return out

def _dir_of(symbol):
    """'PewterCity' -> data/tilesets/{primary,secondary}/pewter_city."""
    want = symbol.replace("_", "").lower()
    for kind in ("primary", "secondary"):
        base = f"{REPO}/data/tilesets/{kind}"
        for name in os.listdir(base):
            if name.replace("_", "").lower() == want:
                return _decomp(os.path.join(base, name))
    raise KeyError(symbol)

def _read_pal(d, p):
    jasc = os.path.join(d, "palettes", f"{p:02}.pal")
    if os.path.exists(jasc):
        # JASC-PAL header is 3 tokens ("JASC-PAL", "0100", "16"), then 16 RGB
        vals = [int(x) for x in open(jasc).read().split()[3:3 + 48]]
        return [tuple(vals[i:i + 3]) for i in range(0, 48, 3)]
    raw = open(os.path.join(d, "palettes", f"{p:02}.gbapal"), "rb").read()
    out = []
    for v in struct.unpack("<16H", raw[:32]):
        out.append(((v & 31) * 255 // 31, ((v >> 5) & 31) * 255 // 31,
                    ((v >> 10) & 31) * 255 // 31))
    return out

HEADERS, _TILES, _METAS, _PALS = {}, {}, {}, {}

def _tiles(symbol):
    if symbol not in _TILES:
        w, h, px = read_indexed_png(os.path.join(_dir_of(symbol), "tiles.png"))
        tiles = []
        for t in range((w // 8) * (h // 8)):
            tx, ty = (t % (w // 8)) * 8, (t // (w // 8)) * 8
            tiles.append([px[(ty + r) * w + tx + c]
                          for r in range(8) for c in range(8)])
        _TILES[symbol] = tiles
    return _TILES[symbol]

def _metatiles(symbol):
    if symbol not in _METAS:
        mt = open(os.path.join(_dir_of(symbol), "metatiles.bin"), "rb").read()
        _METAS[symbol] = [struct.unpack("<8H", mt[i:i + 16])
                          for i in range(0, len(mt), 16)]
    return _METAS[symbol]

def _palettes(symbol):
    if symbol not in _PALS:
        d = _dir_of(symbol)
        _PALS[symbol] = [_read_pal(d, p) for p in range(16)]
    return _PALS[symbol]

def tileset(const):
    """-> (tiles as 64-int lists, metatiles as 8-u16 tuples, 16 palettes)."""
    h = HEADERS[const]
    return _tiles(h["tiles"]), _metatiles(h["metatiles"]), _palettes(h["palettes"])

# ------------------------------------------------------------------ rendering
def render_map(mapname):
    """-> (width px, height px, pixels) or None if the layout is missing."""
    mj = R.maps().get(mapname)
    if not mj: return None
    layout = _LAYOUTS.get(mj.get("layout", ""))
    if not layout: return None
    w, h = layout["width"], layout["height"]
    blocks = open(_decomp(layout["blockdata_filepath"]), "rb").read()
    ptiles, pmetas, ppals = tileset(layout["primary_tileset"])
    stiles, smetas, spals = tileset(layout["secondary_tileset"])
    pals = ppals[:NUM_PALS_IN_PRIMARY] + spals[NUM_PALS_IN_PRIMARY:NUM_PALS_TOTAL]
    pals += [[(0, 0, 0)] * 16] * (16 - len(pals))

    W, H = w * 16, h * 16
    dst = bytearray(W * H)
    for i in range(w * h):
        block = struct.unpack("<H", blocks[i * 2:i * 2 + 2])[0] & 0x3FF
        if block < NUM_METATILES_IN_PRIMARY:
            mt = pmetas[block] if block < len(pmetas) else None
        else:
            s = block - NUM_METATILES_IN_PRIMARY
            mt = smetas[s] if s < len(smetas) else None
        if mt is None: continue
        bx, by = (i % w) * 16, (i // w) * 16
        for layer in (0, 1):                    # bottom under, top over
            for q in range(4):
                e = mt[layer * 4 + q]
                tid, pal = e & 0x3FF, (e >> 12) & 0xF
                if tid < NUM_TILES_IN_PRIMARY:
                    tile = ptiles[tid] if tid < len(ptiles) else None
                else:
                    s = tid - NUM_TILES_IN_PRIMARY
                    tile = stiles[s] if s < len(stiles) else None
                if tile is None: continue
                hf, vf = e & 0x400, e & 0x800
                ox, oy = bx + (q % 2) * 8, by + (q // 2) * 8
                base = pal * 16
                for r in range(8):
                    sr = 7 - r if vf else r
                    dr = (oy + r) * W + ox
                    tr = sr * 8
                    for c in range(8):
                        ci = tile[tr + (7 - c if hf else c)]
                        if layer and ci == 0: continue
                        dst[dr + c] = base + ci
    palette = [c for p in pals for c in p]
    return W, H, dst, palette

_LAYOUTS = {}
def load_layouts():
    data = json.load(open(f"{REPO}/data/layouts/layouts.json"))["layouts"]
    for l in data:
        if l and l.get("id"): _LAYOUTS[l["id"]] = l

# ------------------------------------------------------------------ what to draw
def maps_needed():
    """Every map a section actually crosses: the ground under each trainer
    battle, plus every map the wild-load walk clears."""
    need = set()
    for e in json.load(open(f"{OUT}/encounters.json")):
        if e["kind"] == "wild": continue
        raw = e.get("locationRaw")
        if raw: need.add(raw)
    for per_map in json.load(open(f"{OUT}/wildLoad.json")).values():
        for m in per_map: need.add(m["map"])
    # every map the completionist route acts on (items in houses, gift rooms)
    rt = f"{OUT}/route.json"
    if os.path.exists(rt):
        for st in json.load(open(rt))["stages"]:
            for s in st["steps"]:
                need.add(s["map"])
                # and every map the walk merely passes THROUGH -- the
                # Underground Path is real ground even with nothing to do in it
                for m, _x, _y in s["path"]:
                    need.add(m)
    return sorted(m for m in need if m in R.maps())

def team_sprites():
    """Front sprites for every Pokémon any leg's team fields, recolored with
    the game's own normal.pal, keyed by display name."""
    import engine as _E
    path = f"{OUT}/sections.json"
    if not os.path.exists(path): return {}
    secs = json.load(open(path))["sections"]
    species = set()
    for mode in secs.values():
        for per in mode.values():
            for sec in per.values():
                if not sec: continue
                for t in sec.get("team", []): species.add(t["species"])
                for p in sec.get("partyPlan", []): species.add(p["species"])
                for leg in sec.get("legs", []):
                    for t in leg.get("team", []): species.add(t["species"])
    # every opposing Pokémon too, so fight cards can show the other side
    encp = f"{OUT}/encounters.json"
    if os.path.exists(encp):
        for e in json.load(open(encp)):
            for m in e.get("party") or []:
                species.add(m["species"])
            for m in e.get("wildMons") or []:
                species.add(m["species"])
    # both sides of every in-game trade, for the give -> get cards
    try:
        import tour as _T
        byname = {v["name"]: k for k, v in _E.SPECIES.items()}
        for got, give, *_ in _T.INGAME_TRADE_STOPS:
            for nm in (got, give):
                if nm in byname: species.add(byname[nm])
    except Exception as _ex:
        print("  trade sprites skip:", _ex)
    # every species the Dex can list (obtainable in a run), so its cards all have
    # art even for Pokémon no party or fight ever puts on screen (the spare
    # Eeveelutions, fossils you didn't pick, uncaught legendaries, Johto evos)
    try:
        import progression as _P
        species.update(_P.full_availability().keys())
    except Exception as _ex:
        print("  dex sprites skip:", _ex)
    sdir = os.path.join(ART, "sprites")
    os.makedirs(sdir, exist_ok=True)
    out = {}
    for sp in sorted(species):
        folder = sp.replace("SPECIES_", "").lower()
        base = _decomp(f"graphics/pokemon/{folder}")
        if not os.path.isdir(base): continue
        name = _E.SPECIES[sp]["name"]
        dest = os.path.join(sdir, f"{sp}.png")
        try:
            front = os.path.join(base, "front.png")
            if not os.path.exists(front):
                # a few species (Unown) keep per-form art in subfolders and share
                # one palette at the top — show the first form as the dex sprite
                subs = sorted(d for d in os.listdir(base)
                              if os.path.exists(os.path.join(base, d, "front.png")))
                if subs: front = os.path.join(base, subs[0], "front.png")
            w, h, px = read_indexed_png(_decomp(front))
            vals = [int(x) for x in
                    open(_decomp(os.path.join(base, "normal.pal"))).read().split()[3:3 + 48]]
            pal = [tuple(vals[i:i + 3]) for i in range(0, 48, 3)]
            write_indexed_png(dest, w, h, px, pal, transparent0=True)
            out[name] = f"sprites/{sp}.png"
        except DecompPathError:
            raise      # a tampered path is an error, not a missing sprite
        except Exception as ex:
            print(f"  sprite skip {sp}: {ex}")
    return out

def trainer_pics():
    """Trainer front sprites for every pic class a routed trainer uses:
    front_pic_tables.h maps TRAINER_PIC_X to a symbol, src/data/graphics/
    trainers.h maps the symbol to its png, and the JASC .pal sits beside
    the .gbapal it names."""
    encp = f"{OUT}/encounters.json"
    if not os.path.exists(encp): return {}
    need = {e.get("pic") for e in json.load(open(encp)) if e.get("pic")}
    tbl = open(f"{REPO}/src/data/trainer_graphics/front_pic_tables.h").read()
    pic2sym = dict(re.findall(r"TRAINER_SPRITE\((\w+),\s*(\w+)", tbl))
    gfx = open(f"{REPO}/src/data/graphics/trainers.h").read()
    sym2png = dict(re.findall(r"const u32 (gTrainerFrontPic_\w+)\[\] = INCBIN_U32\(\"([^\"]+)\.4bpp", gfx))
    sym2pal = dict(re.findall(r"const u32 (gTrainerPalette_\w+)\[\] = INCBIN_U32\(\"([^\"]+)\.gbapal", gfx))
    tdir = os.path.join(ART, "tpics")
    os.makedirs(tdir, exist_ok=True)
    out = {}
    for pic in sorted(need):
        sym = pic2sym.get(pic)
        png = sym2png.get(sym) if sym else None
        pal = sym2pal.get((sym or "").replace("FrontPic", "Palette")) if sym else None
        if not png or not pal: 
            print(f"  tpic skip {pic}"); continue
        dest = os.path.join(tdir, f"{pic}.png")
        try:
            w, h, px = read_indexed_png(_decomp(f"{png}.png"))
            vals = [int(x) for x in open(_decomp(f"{pal}.pal")).read().split()[3:3 + 48]]
            palette = [tuple(vals[i:i + 3]) for i in range(0, 48, 3)]
            write_indexed_png(dest, w, h, px, palette, transparent0=True)
            out[pic] = f"tpics/{pic}.png"
        except DecompPathError:
            raise      # a tampered path is an error, not a missing sprite
        except Exception as ex:
            print(f"  tpic skip {pic}: {ex}")
    return out

def _read_plte(path):
    """The PLTE chunk of an indexed PNG -> [(r,g,b), ...]."""
    d = open(path, "rb").read()
    pos, pal = 8, []
    while pos < len(d):
        ln, typ = struct.unpack(">I4s", d[pos:pos + 8])
        if typ == b"PLTE":
            body = d[pos + 8:pos + 8 + ln]
            pal = [(body[i], body[i + 1], body[i + 2]) for i in range(0, ln, 3)]
            break
        pos += 12 + ln
    return pal

@functools.lru_cache(maxsize=1)
def _ow_resolve():
    """OBJ_EVENT_GFX_* -> (source .png, width tiles, height tiles), the overworld
    sprite the game draws for that object. Walks the decomp's own chain:
    graphics_info_pointers (gfx id -> info) -> graphics_info (info -> images pic
    table, w, h) -> pic_tables (table -> first frame's pic symbol) ->
    graphics.h (pic symbol -> INCBIN path). The source .png sits beside the
    .4bpp the game compiles, indexed against the sprite's own palette."""
    oe = f"{REPO}/src/data/object_events"
    ptr = open(f"{oe}/object_event_graphics_info_pointers.h").read()
    id2info = dict(re.findall(r"\[(OBJ_EVENT_GFX_\w+)\]\s*=\s*&(\w+)", ptr))
    ginfo = open(f"{oe}/object_event_graphics_info.h").read()
    info = {}
    for m in re.finditer(r"(gObjectEventGraphicsInfo_\w+) =\s*\{(.*?)\};", ginfo, re.S):
        name, body = m.group(1), m.group(2)
        img = re.search(r"\.images = (\w+)", body)
        w = re.search(r"\.width = (\d+)", body)
        h = re.search(r"\.height = (\d+)", body)
        if img and w and h:
            inanimate = ".inanimate = TRUE" in body
            info[name] = (img.group(1), int(w.group(1)), int(h.group(1)), inanimate)
    pics = open(f"{oe}/object_event_pic_tables.h").read()
    tbl2pic = {}
    for m in re.finditer(r"(\w*PicTable_\w+)\[\] =\s*\{(.*?)\};", pics, re.S):
        first = re.search(r"overworld_frame\((\w+)", m.group(2))
        if first: tbl2pic[m.group(1)] = first.group(1)
    gr = open(f"{oe}/object_event_graphics.h").read()
    pic2png = dict(re.findall(
        r"(gObjectEventPic_\w+)\[\] = INCBIN_\w+\(\"([^\"]+)\.4bpp", gr))
    out = {}
    for gid, isym in id2info.items():
        rec = info.get(isym)
        if not rec: continue
        img, w, h, inanimate = rec
        pic = tbl2pic.get(img)
        png = pic2png.get(pic) if pic else None
        if png:
            out[gid] = (_decomp(f"{png}.png"), w // 8, h // 8, inanimate)
    return out

# Which still frame of a people sheet faces which way, and whether it's mirrored.
# The standard overworld anim uses frame 0 = south (down), 1 = north (up),
# 2 = west (left); east (right) reuses the west frame horizontally flipped
# (sAnimTable_Standard / the OAM hFlip). Frame 0 for anything with fewer frames.
_FACE_FRAME = {"down": (0, False), "up": (1, False), "left": (2, False), "right": (2, True)}
_FACE_MOVES = {"FACE_UP": "up", "FACE_DOWN": "down", "FACE_LEFT": "left", "FACE_RIGHT": "right"}

def facing_of(movement_type):
    """The direction an object stands looking, from its movement type. The four
    FACE_* types are exact; a pacer looks along the first axis in its name; the
    rest default to facing the camera (down)."""
    mt = movement_type or ""
    for k, v in _FACE_MOVES.items():
        if k in mt: return v
    if "LEFT" in mt or "RIGHT" in mt: return "left"     # WALK_LEFT_AND_RIGHT etc.
    if "UP" in mt or "DOWN" in mt: return "up"
    return "down"

def _ow_frame(gid, facing):
    """Compose the object's still frame for `facing` as an indexed sprite (palette
    index 0 transparent). Inanimate objects (item balls) have one frame."""
    png, wt, ht, inanimate = _ow_resolve()[gid]
    w, h, px = read_indexed_png(png)
    pal = _read_plte(png)
    W, H = wt * 8, ht * 8
    idx, flip = (0, False) if inanimate else _FACE_FRAME[facing]
    if idx * W >= w:                # sheet lacks that frame -> fall back to frame 0
        idx, flip = 0, False
    ox = idx * W
    flat = [px[y * w + ox + (W - 1 - x if flip else x)]
            for y in range(H) for x in range(W)]
    return W, H, flat, pal

def _ow_key(gid, face, files):
    """The key of an object's still sprite, its png written the first time it is asked for
    (`files`: key -> png), or None if it can't be drawn. One per (graphics id, facing it
    stands) -- an item ball is inanimate so it keeps its bare id (and the hidden-item marker
    keys off "ITEM_BALL"); a Lass facing right is "LASS_right", so two Lasses looking opposite
    ways don't collapse to one png."""
    if gid not in _ow_resolve(): return None
    key = gid.replace("OBJ_EVENT_GFX_", "") + ("" if _ow_resolve()[gid][3] else "_" + face)
    if key not in files:
        try:
            W, H, flat, pal = _ow_frame(gid, face)
            os.makedirs(os.path.join(ART, "ow"), exist_ok=True)
            write_indexed_png(os.path.join(ART, "ow", f"{key}.png"), W, H, flat, pal, transparent0=True)
            files[key] = f"ow/{key}.png"
        except Exception as ex:
            print(f"  ow skip {key}: {ex}"); return None
    return key

def everyone(files):
    """map -> [[sprite key, pixel height, pixel width, x, y, from, until]]: everybody who stands
    on a map the page draws, stop or not, there once the stop `from` is done and until `until`
    is (npcs.people). Adds their sprites to `files`."""
    import npcs
    rp = f"{OUT}/route.json"
    if not os.path.exists(rp): return {}
    out = {}
    for m, rows in npcs.people(json.load(open(rp)), maps_needed()).items():
        for gid, face, x, y, since, until in rows:
            if (key := _ow_key(gid, face, files)):
                _, wt, ht, _ = _ow_resolve()[gid]
                out.setdefault(m, []).append([key, ht * 8, wt * 8, x, y, since, until])
    return out

def overworld_sprites():
    """Overworld sprites for the objects the route actually stops at -- every
    trainer's body, every item ball, and any NPC/event tile you interact with --
    so the play maps can layer the real graphic on the tile it's anchored to.

    Returns (files, by_map): `files` maps a sprite key to its written png; by_map
    maps map -> {"x,y": [key, pixel height]} at each object-event tile a stop
    lands on. Keyed on the object's graphics id, so identical NPCs share one png.
    Hidden items are bg_events with no sprite, so they carry no anchor (the page
    marks them itself)."""
    rp = f"{OUT}/route.json"
    if not os.path.exists(rp): return {}, {}
    route = json.load(open(rp))
    stops = collections.defaultdict(set)         # map -> {(x,y)} the walk stops at
    for st in route["stages"]:
        for s in st["steps"]:
            stops[s["map"]].add((s["at"][0], s["at"][1]))
    resolve = _ow_resolve()
    files, by_map = {}, {}
    for m, tiles in stops.items():
        mj = R.maps().get(m) or {}
        oe = {(o.get("x", 0), o.get("y", 0)):
              (o.get("graphics_id", ""), o.get("movement_type", ""))
              for o in mj.get("object_events", [])}
        for (x, y) in tiles:
            gid, mt = oe.get((x, y), ("", ""))
            if not gid or gid not in resolve: continue
            _, wt, ht, _ = resolve[gid]
            key = _ow_key(gid, facing_of(mt), files)
            if not key: continue
            # carry BOTH pixel dims: the page anchors the sprite's feet on the
            # tile by height, and sizes its width from wt so non-16-wide sprites
            # (the 32x32 legendary-bird pokemon, 64x64/128x64 specials) keep
            # their aspect instead of being squished into a 16px-wide column.
            by_map.setdefault(m, {})[f"{x},{y}"] = [key, ht * 8, wt * 8]
    return files, by_map

def main():
    force = "--force" in sys.argv
    os.makedirs(ART, exist_ok=True)
    load_layouts()
    HEADERS.update(_headers())
    index, drawn, kept = {}, 0, 0
    for m in maps_needed():
        out = os.path.join(ART, f"{m}.png")
        r = render_map(m)
        if r is None:
            print(f"  skip {m}: no layout"); continue
        W, H, dst, palette = r
        if force or not os.path.exists(out):
            write_indexed_png(out, W, H, dst, palette); drawn += 1
        else:
            kept += 1
        index[m] = {"w": W, "h": H}
    trainers = {const: [mp, x, y]
                for const, (mp, x, y) in R.trainer_tiles().items()
                if mp in index}
    # outdoor connections with their offsets, so adjacent maps can be
    # stitched back into one continuous picture
    conns = {}
    for m in index:
        mj = R.maps().get(m) or {}
        rows = []
        for c in (mj.get("connections") or []):
            nb = R._const_name(c["map"])
            if nb in index:
                rows.append([c["direction"], int(c.get("offset", 0)), nb])
        if rows: conns[m] = rows
    sprites = team_sprites()
    ow_files, ow_by_map = overworld_sprites()
    people = everyone(ow_files)
    with open(os.path.join(ART, "index.json"), "w") as f:
        json.dump({"maps": index, "trainers": trainers,
                   "connections": conns, "sprites": sprites, "tpics": trainer_pics(),
                   "ow": ow_files, "owByMap": ow_by_map, "people": people}, f)
    size = sum(os.path.getsize(os.path.join(ART, f"{m}.png")) for m in index)
    print(f"maps: {len(index)} ({drawn} drawn, {kept} kept), "
          f"{size/1e6:.2f} MB of PNG; trainers placed: {len(trainers)}; "
          f"sprites: {len(sprites)}; overworld sprites: {len(ow_files)}; "
          f"people: {sum(map(len, people.values()))}")

if __name__ == "__main__":
    main()
