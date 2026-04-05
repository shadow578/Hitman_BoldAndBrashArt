import os
import re
import shutil
import subprocess
import sys
import yaml
from pathlib import Path
from typing import TypedDict

CONFIG_FILE = Path("extract.config.yaml")


class ExtractorConfig(TypedDict):
    game_runtime_dir: Path
    temp_dir: Path
    content_out_dir: Path
    write_info: bool
    auto_open_tga: bool
    interactive: bool


class ExtractedTextureInfo(TypedDict):
    chunk: int
    chunk_patch: int | None
    text_hash: str
    texd_hash: str
    text_file: Path
    texd_file: Path


def load_config() -> ExtractorConfig:
    """Load Configuration from yaml."""
    if not CONFIG_FILE.exists():
        print(f"Config file {CONFIG_FILE} not found!")
        sys.exit(1)

    config = yaml.safe_load(CONFIG_FILE.read_text())

    game_runtime_dir = config.get("game_dir")
    game_runtime_dir = (
        (Path(game_runtime_dir) / "Runtime") if game_runtime_dir else None
    )
    if not game_runtime_dir or not game_runtime_dir.exists():
        print(
            f"Game runtime directory not found or not specified in config: {game_runtime_dir}"
        )
        sys.exit(1)

    temp_dir = config.get("temp_dir")
    temp_dir = Path(temp_dir) if temp_dir else None
    if not temp_dir:
        print(f"Temp directory not specified in config!")
        sys.exit(1)

    content_out_dir = config.get("content_dir")
    content_out_dir = Path(content_out_dir) if content_out_dir else None
    if not content_out_dir:
        print(f"Content output directory not specified in config!")
        sys.exit(1)

    write_info = config.get("write_info", True)
    auto_open_tga = config.get("auto_open_tga", False)
    interactive = config.get("interactive", False)

    return ExtractorConfig(
        game_runtime_dir=game_runtime_dir,
        temp_dir=temp_dir,
        content_out_dir=content_out_dir,
        write_info=write_info,
        auto_open_tga=auto_open_tga,
        interactive=interactive,
    )


def get_ioi_hash(ioi_path: str) -> str:
    """Calculate IOI hash using rpkg-cli tool"""

    cmd = ["bin/rpkg/rpkg-cli.exe", "-compute_ioi_hash", ioi_path]
    try:
        result = subprocess.run(cmd, check=True, capture_output=True, text=True)
        result = result.stdout.strip()
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"Error computing IOI hash for {ioi_path}: {e}")

    if not result:
        raise RuntimeError(f"No output from rpkg-cli for {ioi_path}")

    pattern = r"IOI Hash: ([0-9A-F]{16})"
    match = re.search(pattern, result)
    if match:
        return match.group(1)
    else:
        raise RuntimeError(
            f"Unexpected output format from rpkg-cli for {ioi_path}: {result}"
        )


def extract_texture(
    temp_dir: Path, game_runtime_dir: Path, text_hash: str, texd_hash: str
) -> ExtractedTextureInfo:
    """Extract texture resource (TEXT and TEXD + meta) using rpkg-cli tool"""
    extract_dir = temp_dir / (text_hash + "_" + texd_hash)

    cmd = [
        "bin/rpkg/rpkg-cli.exe",
        "-output_path",
        str(extract_dir),
        "-filter",
        f"{text_hash},{texd_hash}",
        "-extract_latest_hash",
        str(game_runtime_dir),
    ]
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as e:
        raise RuntimeError(
            f"Failed to extract TEXT={text_hash} and TEXD={texd_hash}: {e}"
        )

    # find TEXT and TEXD files
    text_file = None
    texd_file = None
    for file in extract_dir.rglob("*"):
        suffix = file.suffix.lower()
        if suffix == ".text":
            text_file = file
        elif suffix == ".texd":
            texd_file = file
    if (
        not text_file
        or not texd_file
        or not text_file.exists()
        or not texd_file.exists()
    ):
        raise RuntimeError(f"Failed to find TEXT and TEXD files in {extract_dir}")

    # figure out chunk and patch from directory name
    # TEXT will be in <extract_dir>/chunk0patch1/TEXT/007716D482D09876.TEXT
    # TEXD will be in <extract_dir>/chunk0patch1/TEXD/007716D482D09876.TEXD
    text_chunk_dir_name = text_file.parent.parent.stem
    texd_chunk_dir_name = texd_file.parent.parent.stem

    if text_chunk_dir_name != texd_chunk_dir_name:
        raise RuntimeError(
            f"TEXT and TEXD defined in different chunks: {text_chunk_dir_name} vs {texd_chunk_dir_name}"
        )

    pattern = r"chunk(\d+)(?:patch(\d+))?"
    match = re.match(pattern, text_chunk_dir_name)
    if not match:
        raise RuntimeError(f"Unexpected chunk directory format: {text_chunk_dir_name}")

    chunk = int(match.group(1))
    chunk_patch = int(match.group(2)) if match.group(2) else None

    return ExtractedTextureInfo(
        chunk=chunk,
        chunk_patch=chunk_patch,
        text_hash=text_hash,
        texd_hash=texd_hash,
        text_file=text_file,
        texd_file=texd_file,
    )


def get_output_dir(content_out_dir: Path, names: list[str], chunk: int | None) -> Path:
    """Get output directory for converted TGA and meta based on chunk and names."""
    if chunk is None or chunk < 0 or chunk > 30:
        raise ValueError(f"Unexpected chunk number: {chunk}")

    out_dir = content_out_dir / f"chunk{chunk}"
    for part in names:
        out_dir /= part

    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def convert_texture_to_smf(out_dir: Path, texture: ExtractedTextureInfo) -> Path | None:
    """Convert extracted TEXT and TEXD to TGA + meta for patching with SMF."""
    tga_name = f"{texture['text_hash']}~{texture['texd_hash']}.texture"
    tga_file = out_dir / (tga_name + ".tga")
    meta_file = out_dir / (tga_name + ".tga.meta")

    if tga_file.exists() or meta_file.exists():
        print(
            f"Output files already exist for {texture['text_hash']} and {texture['texd_hash']}, abort!"
        )
        return None

    cmd = [
        "bin/tonytools/HMTextureTools",
        "convert",
        "H3",
        str(texture["text_file"]),
        str(tga_file),
        "--texd",
        str(texture["texd_file"]),
        "--metapath",
        str(meta_file),
    ]
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as e:
        print(
            f"Failed to convert TEXT={texture['text_hash']} and TEXD={texture['texd_hash']} to TGA: {e}"
        )
        return None

    if not tga_file.exists() or not meta_file.exists():
        raise RuntimeError(
            f"TGA or meta not found for {texture['text_hash']} and {texture['texd_hash']}"
        )

    return tga_file


def write_info_file(
    out_dir: Path, texture: ExtractedTextureInfo, text_ioi_path: str, texd_ioi_path: str
) -> None:
    """Write info about the extracted texture to a text file for reference."""
    # with open((out_dir / "hashlist.txt"), "w") as f:
    #    f.write(f"{texture['text_hash']}.TEXT,{text_ioi_path}\n")
    #    f.write(f"{texture['texd_hash']}.TEXD,{texd_ioi_path}\n")

    with open((out_dir / "meta.yaml"), "w") as f:
        info = {
            "chunk": texture["chunk"],
            "chunk_patch": texture["chunk_patch"],
            "text_hash": texture["text_hash"],
            "texd_hash": texture["texd_hash"],
            "text_ioi_path": text_ioi_path,
            "texd_ioi_path": texd_ioi_path,
        }
        yaml.dump(info, f)


if __name__ == "__main__":
    config = load_config()

    text_ioi_path = sys.argv[1] if len(sys.argv) > 1 else None
    # text_ioi_path = "[assembly:/_pro/environment/textures/props/street_props/paris_magazine_a.texture?/diffuse_a.tex](ascolormap).pc_tex"

    if not text_ioi_path:
        if config["interactive"]:
            text_ioi_path = input("IOI path (.pc_tex): ")
        else:
            print("Usage: extract.py <ioi_texture_path>")
            print(
                "Example: extract.py [assembly:/_pro/environment/textures/props/street_props/paris_magazine_a.texture?/diffuse_a.tex](ascolormap).pc_tex"
            )
            sys.exit(1)

    if text_ioi_path.endswith(".pc_tex"):
        texd_ioi_path = text_ioi_path.replace(".pc_tex", ".pc_mipblock1")
    else:
        print(f"Provided IOI path must be .pc_tex, but is not: {text_ioi_path}")
        sys.exit(1)

    # convert from IOI path to output path
    # for example: [assembly:/_pro/environment/textures/props/street_props/paris_magazine_a.texture?/diffuse_a.tex](ascolormap).pc_tex
    # will be ["paris_magazine_a", "diffuse_a"]
    pattern = r"\/([a-zA-Z0-9_]+)\.texture\?\/([a-zA-Z0-9_]+)\.tex"
    match = re.search(pattern, text_ioi_path)
    if not match:
        print(f"Failed to parse IOI path: {text_ioi_path}, using fallback names")
        names = ["unknown_texture", "diffuse_unknown"]
    else:
        names = [match.group(1), match.group(2)]

    print("Details:")
    print(f"TEXT: {text_ioi_path}")
    print(f"TEXD: {texd_ioi_path}")
    print(f"Output: {'/'.join(names)}")

    print("Hashing...")
    text_hash = get_ioi_hash(text_ioi_path)
    texd_hash = get_ioi_hash(texd_ioi_path)

    print("Hashes:")
    print(f"TEXT: {text_hash} ({text_ioi_path})")
    print(f"TEXD: {texd_hash} ({texd_ioi_path})")

    print("Extracting texture...")
    texture = extract_texture(
        config["temp_dir"], config["game_runtime_dir"], text_hash, texd_hash
    )

    print("Extracted Texure Info:")
    print(f"Chunk: {texture['chunk']} Patch: {texture['chunk_patch']}")
    print(f"TEXT Temp File: {texture['text_file']}")
    print(f"TEXD Temp File: {texture['texd_file']}")

    out_dir = get_output_dir(config["content_out_dir"], names, texture["chunk"])

    print("Converting to TGA + Meta...")
    tga_file = convert_texture_to_smf(out_dir, texture)
    if tga_file:
        print("Successfully converted to TGA + Meta!")

        if config["auto_open_tga"]:
            os.startfile(tga_file)
    else:
        print("Did not convert!")

    shutil.rmtree(config["temp_dir"])

    if config["write_info"]:
        print("Writing info file...")
        write_info_file(out_dir, texture, text_ioi_path, texd_ioi_path)

    print("\n\n-- Summary --")
    print(f"TEXT: {text_ioi_path} -> {text_hash}")
    print(f"TEXD: {texd_ioi_path} -> {texd_hash}")
    print(f"Chunk: {texture['chunk']} Patch: {texture['chunk_patch']}")
    print(f"Output: {tga_file if tga_file else 'Failed'}")
