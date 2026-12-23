#!/usr/bin/env python3
"""Create a low-memory variant of a resource pack by freezing animations and downscaling PNGs.

Options:
- --strip-animation: keep only the first frame of animated textures and remove their
  animation metadata (other .mcmeta fields are preserved).
- --namespaces ns1,ns2: only downscale textures belonging to these namespaces.
  Leave empty to downscale all non-protected textures.
- Font bitmap textures referenced by assets/*/font/*.json and GUI/font/UI folders
  are never modified.
- Animated textures that are not stripped are only scaled by divisors that keep
  every frame height intact.
- Output defaults to the same folder as the input: resource_pack.zip -> resource_pack_lite.zip.

Usage:
    python tools/make_lite_pack.py resource_pack.zip [resource_pack_lite.zip] \
        [--max-size 256] [--strip-animation] [--namespaces dragon_mecha_overlord,eagle_ascendant]
"""
import argparse
import io
import json
import math
import os
import struct
import sys
import zipfile
import zlib
from pathlib import Path
from PIL import Image

Image.MAX_IMAGE_PIXELS = None

PROTECTED_TEXTURE_FOLDERS = {
    "gui", "font", "misc", "map", "mob_effect", "painting",
    "particle", "environment", "trims", "colormap",
}


def strip_quotes(value):
    return value.strip().strip('"').strip("'")


def default_output(input_path):
    path = Path(input_path)
    if path.stem.lower().endswith("_lite"):
        return str(path.with_name(path.stem + "_out" + path.suffix))
    return str(path.with_name(path.stem + "_lite" + path.suffix))


def read_zip_entry(zf, raw_file, info):
    try:
        return zf.read(info)
    except zipfile.BadZipFile:
        # CraftEngine's deduplicate option lets central-directory aliases share one
        # local entry whose stored filename belongs to the first occurrence.
        raw_file.seek(info.header_offset)
        header = raw_file.read(30)
        if len(header) != 30 or header[:4] != b"PK\x03\x04":
            raise
        name_len, extra_len = struct.unpack_from("<HH", header, 26)
        raw_file.seek(info.header_offset + 30 + name_len + extra_len)
        payload = raw_file.read(info.compress_size)
        if info.compress_type == zipfile.ZIP_STORED:
            data = payload
        elif info.compress_type == zipfile.ZIP_DEFLATED:
            data = zlib.decompress(payload, -15)
        else:
            raise zipfile.BadZipFile(f"Unsupported compression method: {info.compress_type}")
        if (zlib.crc32(data) & 0xFFFFFFFF) != info.CRC:
            raise zipfile.BadZipFile(f"CRC mismatch: {info.filename}")
        return data


def collect_font_textures(entry_map, raw_file, source):
    protected = set()
    for name, entry in entry_map.items():
        if not name.endswith(".json"):
            continue
        parts = name.split("/")
        if len(parts) < 4 or parts[0] != "assets" or parts[2] != "font":
            continue
        try:
            obj = json.loads(read_zip_entry(source, raw_file, entry))
        except Exception:
            continue
        providers = obj.get("providers") if isinstance(obj, dict) else None
        if not isinstance(providers, list):
            continue
        for provider in providers:
            if not isinstance(provider, dict) or provider.get("type") != "bitmap":
                continue
            file = provider.get("file")
            if not isinstance(file, str):
                continue
            if ":" in file:
                namespace, path = file.split(":", 1)
            else:
                namespace, path = "minecraft", file
            if not path.lower().endswith(".png"):
                path += ".png"
            protected.add(f"assets/{namespace}/textures/{path}".lower())
    return protected


def is_protected_texture(name, protected_font_textures):
    lower = name.lower()
    if lower in protected_font_textures:
        return True
    parts = lower.split("/")
    if parts and parts[-1] == "pack.png":
        return True
    if len(parts) >= 5 and parts[0] == "assets" and parts[2] == "textures":
        if parts[3] in PROTECTED_TEXTURE_FOLDERS:
            return True
    return False


def texture_namespace(name):
    parts = name.lower().split("/")
    for index, part in enumerate(parts):
        if part == "assets" and index + 2 < len(parts) and parts[index + 2] == "textures":
            return parts[index + 1]
    return None


def animated_frame_heights(anim, width, height):
    candidates = set()
    if width > 0 and height % width == 0:
        candidates.add(width)
    frames = anim.get("frames") if isinstance(anim, dict) else None
    if isinstance(frames, list) and frames:
        max_index = 0
        for frame in frames:
            index = frame.get("index", 0) if isinstance(frame, dict) else frame
            try:
                max_index = max(max_index, int(index))
            except (TypeError, ValueError):
                pass
        counts = {max_index + 1, len(frames)}
        for count in counts:
            if count > 0 and height % count == 0:
                candidates.add(height // count)
    return {value for value in candidates if value > 0}


def find_animated_divisor(width, height, frame_heights, max_size):
    if not frame_heights:
        return None
    need = max(1, (width + max_size - 1) // max_size)
    common = math.gcd(width, height)
    for frame_height in frame_heights:
        common = math.gcd(common, frame_height)
    if common <= 1:
        return None
    for divisor in range(need, common + 1):
        if common % divisor == 0:
            return divisor
    return None


def save_image(image, new_width, new_height):
    has_alpha = "A" in image.getbands() or "transparency" in image.info
    rgba = image.convert("RGBA")
    palette_limited = rgba.getcolors(maxcolors=257) is not None
    if (new_width, new_height) == image.size:
        result = image
    elif palette_limited:
        result = rgba.resize((new_width, new_height), Image.Resampling.NEAREST)
    elif has_alpha:
        result = rgba.resize((new_width, new_height), Image.Resampling.LANCZOS)
    else:
        result = image.convert("RGB").resize((new_width, new_height), Image.Resampling.LANCZOS)
    output = io.BytesIO()
    result.save(output, format="PNG", optimize=True, compress_level=9)
    return output.getvalue()


def resize_image(data, animated, anim_metadata, max_size):
    image = Image.open(io.BytesIO(data))
    image.load()
    width, height = image.size
    if animated:
        if not isinstance(anim_metadata, dict):
            return data, width, height, width, height
        frame_heights = animated_frame_heights(anim_metadata, width, height)
        divisor = find_animated_divisor(width, height, frame_heights, max_size)
        if divisor is None or divisor < 2:
            return data, width, height, width, height
        new_width = width // divisor
        new_height = height // divisor
    else:
        if max(width, height) <= max_size:
            return data, width, height, width, height
        scale = max_size / max(width, height)
        new_width = max(1, round(width * scale))
        new_height = max(1, round(height * scale))
    return save_image(image, new_width, new_height), width, height, new_width, new_height


def freeze_animation(data, max_size, downscale):
    image = Image.open(io.BytesIO(data))
    image.load()
    width, height = image.size
    if width <= 0 or height < width or height % width != 0:
        return None
    frame = image.crop((0, 0, width, width))
    if downscale and width > max_size:
        new_width = max_size
        new_height = max_size
    else:
        new_width = width
        new_height = width
    return save_image(frame, new_width, new_height), width, height, new_width, new_height


def run(input_path, output_path, max_size, progress=None, strip_animation=False, namespaces=None):
    input_path = os.path.abspath(input_path)
    output_path = os.path.abspath(output_path)
    if not os.path.isfile(input_path):
        raise FileNotFoundError(f"Input pack not found: {input_path}")
    if input_path.lower() == output_path.lower():
        raise ValueError("Output path must be different from the input pack path")
    if max_size < 8:
        raise ValueError("max size must be at least 8")
    namespace_filter = {name.strip().lower() for name in (namespaces or []) if name and name.strip()}
    parent = os.path.dirname(output_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    with open(input_path, "rb") as raw_file, zipfile.ZipFile(input_path) as source:
        entries = source.infolist()
        entry_map = {entry.filename: entry for entry in entries}
        names = set(entry_map)
        protected_font_textures = collect_font_textures(entry_map, raw_file, source)

        frozen_pngs = set()
        frozen_meta_updates = {}
        if strip_animation:
            for entry in entries:
                name = entry.filename
                if not name.lower().endswith(".png"):
                    continue
                if is_protected_texture(name, protected_font_textures):
                    continue
                mcmeta_name = name + ".mcmeta"
                if mcmeta_name not in entry_map:
                    continue
                try:
                    meta_obj = json.loads(read_zip_entry(source, raw_file, entry_map[mcmeta_name]))
                except Exception:
                    continue
                if not isinstance(meta_obj, dict) or not isinstance(meta_obj.get("animation"), dict):
                    continue
                try:
                    data = read_zip_entry(source, raw_file, entry)
                    image = Image.open(io.BytesIO(data))
                    width, height = image.size
                except Exception:
                    continue
                if width <= 0 or height < width or height % width != 0:
                    continue
                frozen_pngs.add(name)
                updated_meta = dict(meta_obj)
                updated_meta.pop("animation", None)
                frozen_meta_updates[mcmeta_name] = updated_meta

        changed = 0
        animations_frozen = 0
        skipped_protected = 0
        skipped_namespace = 0
        original_pixels = 0
        new_pixels = 0
        total = len(entries)
        processed = 0

        with zipfile.ZipFile(output_path, "w") as target:
            for entry in entries:
                name = entry.filename
                if entry.is_dir():
                    processed += 1
                    if progress:
                        progress(processed, total)
                    continue

                if name in frozen_meta_updates:
                    updated_meta = frozen_meta_updates[name]
                    if updated_meta:
                        data = json.dumps(updated_meta, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                        info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                        info.compress_type = zipfile.ZIP_DEFLATED
                        info.external_attr = 0o600 << 16
                        target.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
                    processed += 1
                    if progress:
                        progress(processed, total)
                    continue

                data = read_zip_entry(source, raw_file, entry)
                if name.lower().endswith(".png"):
                    try:
                        preview = Image.open(io.BytesIO(data))
                        width, height = preview.size
                    except Exception:
                        width = height = 0
                    if width and height:
                        original_pixels += width * height
                        protected = is_protected_texture(name, protected_font_textures)
                        if protected:
                            skipped_protected += 1
                            new_pixels += width * height
                        elif name in frozen_pngs:
                            allow_downscale = not namespace_filter or texture_namespace(name) in namespace_filter
                            result = freeze_animation(data, max_size, allow_downscale)
                            if result is None:
                                new_pixels += width * height
                            else:
                                new_data, old_w, old_h, new_w, new_h = result
                                data = new_data
                                changed += 1
                                animations_frozen += 1
                                new_pixels += new_w * new_h
                        else:
                            allow_downscale = not namespace_filter or texture_namespace(name) in namespace_filter
                            if not allow_downscale:
                                skipped_namespace += 1
                                new_pixels += width * height
                            else:
                                mcmeta_name = name + ".mcmeta"
                                animated = False
                                anim_metadata = None
                                if mcmeta_name in names:
                                    try:
                                        meta = json.loads(read_zip_entry(source, raw_file, entry_map[mcmeta_name]))
                                        anim = meta.get("animation") if isinstance(meta, dict) else None
                                        if isinstance(anim, dict):
                                            animated = True
                                            anim_metadata = anim
                                    except Exception:
                                        pass
                                new_data, old_w, old_h, new_w, new_h = resize_image(
                                    data, animated, anim_metadata, max_size
                                )
                                if (new_w, new_h) != (old_w, old_h):
                                    changed += 1
                                    data = new_data
                                new_pixels += new_w * new_h

                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                target.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
                processed += 1
                if progress:
                    progress(processed, total)

    return {
        "input": input_path,
        "output": output_path,
        "output_size": os.path.getsize(output_path),
        "changed": changed,
        "animations_frozen": animations_frozen,
        "skipped_protected": skipped_protected,
        "skipped_namespace": skipped_namespace,
        "namespaces": sorted(namespace_filter),
        "max_size": max_size,
        "original_pixels": original_pixels,
        "new_pixels": new_pixels,
    }


def print_result(result):
    print(f"wrote {result['output']} ({result['output_size'] / 1e6:.2f} MB)")
    print(f"changed {result['changed']} PNG files (frozen animations: {result['animations_frozen']}, max size {result['max_size']}px)")
    if result["namespaces"]:
        print(f"downscale namespace filter: {', '.join(result['namespaces'])}")
    print(f"kept {result['skipped_protected']} protected font/UI textures")
    print(f"decoded RGBA estimate: {result['original_pixels'] * 4 / 1e6:.1f} MB -> {result['new_pixels'] * 4 / 1e6:.1f} MB")
    print("note: the pack hash changes; players will download the lite pack once.")


def interactive():
    print("CraftEngine Lite Pack generator")
    print("Drag a resource pack .zip into this window or paste its path.")
    raw = strip_quotes(input("Input pack zip: "))
    if not raw:
        return
    suggested = default_output(raw)
    output = strip_quotes(input(f"Output zip [{suggested}]: ")) or suggested
    size_text = input("Max texture size in px [256]: ").strip()
    max_size = int(size_text) if size_text else 256
    freeze = input("Freeze animations? [y/N]: ").strip().lower() in ("y", "yes")
    namespaces_text = input("Namespaces to downscale (comma separated, empty = all): ").strip()
    namespaces = [name.strip() for name in namespaces_text.split(",") if name.strip()] or None
    try:
        print_result(run(raw, output, max_size, strip_animation=freeze, namespaces=namespaces))
    except Exception as error:
        print(f"ERROR: {error}")
    input("Press Enter to exit...")


def main():
    if len(sys.argv) == 1:
        interactive()
        return
    parser = argparse.ArgumentParser(description="Create a low-memory lite resource pack.")
    parser.add_argument("input", help="input resource pack .zip")
    parser.add_argument("output", nargs="?", help="output .zip (default: <input>_lite.zip next to the input)")
    parser.add_argument("--max-size", type=int, default=256, help="maximum texture edge in pixels (default: 256)")
    parser.add_argument("--strip-animation", action="store_true", help="freeze animated textures to their first frame")
    parser.add_argument("--namespaces", default="", help="comma-separated namespace whitelist for texture downscaling")
    args = parser.parse_args()
    namespaces = [name.strip() for name in args.namespaces.split(",") if name.strip()] or None
    output = args.output or default_output(args.input)
    try:
        print_result(run(
            args.input, output, args.max_size,
            strip_animation=args.strip_animation,
            namespaces=namespaces,
        ))
    except Exception as error:
        print(f"ERROR: {error}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
