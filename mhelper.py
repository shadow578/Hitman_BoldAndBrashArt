import os
import re
import shutil
import subprocess
import sys
import requests
import yaml
from pathlib import Path
from time import perf_counter
from typing import Generator, Literal, TypedDict
from concurrent.futures import ThreadPoolExecutor, as_completed

CONFIG_FILE = Path("mhelper.config.yaml")

# as per https://glaciermodding.org/docs/modding/hitman/guides/locating_locations#hitman-3
# dict[int 'chunk', tuple[str 'name', str | None'in-game location']]
CHUNK_DETAILS = {
    0: ("boot", "dubai"),
    1: ("base", None),
    2: ("season3", None),
    3: ("bulldog", "dartmoor"),
    4: ("fox", "berlin"),
    5: ("llama", "mendoza"),
    6: ("rat", "chongqing"),
    7: ("wolverine", "romania"),
    8: ("legacy", None),
    9: ("season2", None),
    10: ("stingray", "haven island"),
    11: ("falcon", "prison sniper map"),
    12: ("raccoon", "new york"),
    13: ("seagull", "hantu port sniper map"),
    14: ("hawk", "himmelstein sniper map"),
    15: ("magpie", "isle of sgail"),
    16: ("skunk", "whittleton creek"),
    17: ("mongoose", "mumbai"),
    18: ("hippo", "santa fortuna"),
    19: ("flamingo", "miami"),
    20: ("sheep", "hawkes bay"),
    21: ("season1", None),
    22: ("snowcrane", "hokkaido"),
    23: ("bull", "colorado"),
    24: ("tiger", "bangkok"),
    25: ("spider", "marrakesh"),
    26: ("octopus", "sapienza"),
    27: ("peacock", "paris"),
    28: ("dugong", "ambrose island"),
    29: ("vanilla", "safehouse"),
}


class ExtractorConfig(TypedDict):
    game_runtime_dir: Path
    game_exe: Path
    smf_deploy_exe: Path
    temp_dir: Path
    content_out_dir: Path
    write_info: bool
    auto_open_tga: bool
    interactive: bool


class HashProbeResult(TypedDict):
    hash: str
    chunk: int
    chunk_patch: int | None
    resource_type: str


class ExtractedTextureInfo(TypedDict):
    chunk: int
    chunk_patch: int | None
    text_hash: str
    texd_hash: str | None
    text_file: Path
    texd_file: Path | None


class DoExtractResult(TypedDict):
    text_ioi_path: str
    texd_ioi_path: str | None
    text_hash: str
    texd_hash: str | None
    chunk: int
    chunk_patch: int | None
    tga_file: Path | None
    is_success: bool
    has_texd: bool


def print_do_extract_result(result: DoExtractResult) -> None:
    print(f"TEXT: {result['text_ioi_path']} -> {result['text_hash']}")
    if result["has_texd"]:
        print(f"TEXD: {result['texd_ioi_path']} -> {result['texd_hash']}")
    else:
        print("TEXD: N/A")
    print(f"Chunk: {result['chunk']} Patch: {result['chunk_patch']}")
    print(f"Output: {result['tga_file'] if result['tga_file'] else 'Failed'}")


def format_chunk_patch(chunk: int, patch: int | None) -> str:
    """Format chunk and patch into string like chunk0patch1 or chunk0 if no patch."""
    return f"chunk{chunk}" + (f"patch{patch}" if patch is not None else "")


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

    game_exe = config.get("game_exe")
    game_exe = Path(game_exe) if game_exe else None
    if not game_exe or not game_exe.exists():
        print(f"Game executable not found or not specified in config: {game_exe}")
        sys.exit(1)

    smf_deploy_exe = config.get("smf_deploy_exe")
    smf_deploy_exe = Path(smf_deploy_exe) if smf_deploy_exe else None
    if not smf_deploy_exe or not smf_deploy_exe.exists():
        print(
            f"SMF Deploy executable not found or not specified in config: {smf_deploy_exe}"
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
        game_exe=game_exe,
        smf_deploy_exe=smf_deploy_exe,
        temp_dir=temp_dir,
        content_out_dir=content_out_dir,
        write_info=write_info,
        auto_open_tga=auto_open_tga,
        interactive=interactive,
    )


lookups_cache = {}


def get_ioi_path(
    hash: str, type: Literal["TEXT", "TEXD"], temp_dir: Path
) -> str | None:
    """Reverse lookup IOI path from hash using hash list. Will download hash list if not present in temp dir."""
    lookup_file = temp_dir / f"{type}.json"

    if not type in lookups_cache:
        if not lookup_file.exists():
            print(f"Downloading {type} hash list...")
            temp_dir.mkdir(parents=True, exist_ok=True)

            url = f"https://github.com/glacier-modding/Hitman-Hashes/raw/refs/heads/main/paths/{type}.json"
            resp = requests.get(url)
            resp.raise_for_status()
            with open(lookup_file, "wb") as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    f.write(chunk)

        print(f"Loading {type} hash list...")
        with open(lookup_file, "r", encoding="utf-8") as f:
            hash_lookup = yaml.safe_load(f)
        lookups_cache[type] = hash_lookup
    else:
        print(f"Using cached {type} hash list...")
        hash_lookup = lookups_cache[type]

    print(f"Looking up hash {hash} of type {type}...")
    for entry in hash_lookup:
        if entry["hash"].lower() == hash.lower():
            return entry["path"]

    return None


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


def hash_probe(
    hash: str,
    game_runtime_dir: Path,
) -> list[HashProbeResult]:
    """Run rpkg-cli hash probe to get info about the chunk the hash is in (+ resource type)"""
    cmd = [
        "bin/rpkg/rpkg-cli.exe",
        "-filter",
        hash,
        "-hash_probe",
        str(game_runtime_dir),
    ]
    try:
        result = subprocess.run(cmd, check=True, capture_output=True, text=True)
        result = result.stdout
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"Failed probe for hash {hash}: {e}")

    if not result:
        raise RuntimeError(f"No output from rpkg-cli for {hash}")

    # hash_probe may have multiple results, preprocess to extract only the output (starts with hash, ends with empty line)
    matches = []
    in_capture = False
    for line in result.splitlines():
        if line.startswith(hash):
            in_capture = True
            matches.append(line + "\n")
        if in_capture:
            matches[-1] += line + "\n"
        if in_capture and line.strip() == "":
            in_capture = False

    pattern = re.compile(
        rf"{hash} is in RPKG file: chunk(\d+)(?:patch(\d+))?.rpkg[\S\s]*\s+- Resource type: (.+)\n"
    )
    results = []
    for match_str in matches:
        match = pattern.search(match_str)
        if match:
            chunk = int(match.group(1))
            chunk_patch = int(match.group(2)) if match.group(2) else None
            resource_type = match.group(3)

            results.append(
                HashProbeResult(
                    hash=hash,
                    chunk=chunk,
                    chunk_patch=chunk_patch,
                    resource_type=resource_type,
                )
            )
        else:
            print(
                f"Unexpected format in rpkg-cli output for hash {hash} probe: {match_str}"
            )

    return results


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
    # TEXD is optional
    text_file = None
    texd_file = None
    for file in extract_dir.rglob("*"):
        suffix = file.suffix.lower()
        if suffix == ".text":
            text_file = file
        elif suffix == ".texd":
            texd_file = file
    if not text_file or not text_file.exists():
        raise RuntimeError(f"Failed to find TEXT file in {extract_dir}")

    if not texd_file or not texd_file.exists():
        print(
            f"Warning: Failed to find TEXD file in {extract_dir}, continuing with only TEXT"
        )

    # figure out chunk and patch from directory name
    # TEXT will be in <extract_dir>/chunk0patch1/TEXT/007716D482D09876.TEXT
    # TEXD will be in <extract_dir>/chunk0patch1/TEXD/007716D482D09876.TEXD
    text_chunk_dir_name = text_file.parent.parent.stem

    if texd_file:
        texd_chunk_dir_name = texd_file.parent.parent.stem
        if text_chunk_dir_name != texd_chunk_dir_name:
            raise RuntimeError(
                f"TEXT and TEXD defined in different chunks: {text_chunk_dir_name} vs {texd_chunk_dir_name}"
            )

    pattern = r"chunk(\d+)(?:patch(\d+))?"
    match = re.match(pattern, text_chunk_dir_name)
    if not match:
        raise RuntimeError(f"Unexpected chunk name format: {text_chunk_dir_name}")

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

    has_texd = texture["texd_file"] is not None and texture["texd_file"].exists()
    tga_name = (
        f"{texture['text_hash']}~{texture['texd_hash']}.texture"
        if has_texd
        else f"{texture['text_hash']}.texture"
    )
    tga_file = out_dir / (tga_name + ".tga")
    meta_file = out_dir / (tga_name + ".tga.meta")

    if tga_file.exists() or meta_file.exists():
        print(f"Output files already exist, aborting for: {tga_file} and {meta_file}")
        return None

    cmd = [
        "bin/tonytools/HMTextureTools",
        "convert",
        "H3",
        str(texture["text_file"]),
        str(tga_file),
        "--metapath",
        str(meta_file),
    ]
    if has_texd:
        cmd += [
            "--texd",
            str(texture["texd_file"]),
        ]

    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as e:
        print(
            f"Failed to convert TEXT={texture['text_hash']} and TEXD={texture['texd_hash'] if has_texd else 'N/A'} to TGA: {e}"
        )
        return None

    if not tga_file.exists() or not meta_file.exists():
        raise RuntimeError(
            f"TGA or meta not found for {texture['text_hash']} and {texture['texd_hash'] if has_texd else 'N/A'}"
        )

    return tga_file


def write_info_file(
    out_dir: Path,
    chunk: int,
    chunk_patch: int | None,
    text_hash: str,
    texd_hash: str | None,
    text_ioi_path: str,
    texd_ioi_path: str | None,
) -> None:
    """Write info about the extracted texture to a text file for reference."""
    # with open((out_dir / "hashlist.txt"), "w") as f:
    #    f.write(f"{texture['text_hash']}.TEXT,{text_ioi_path}\n")
    #    f.write(f"{texture['texd_hash']}.TEXD,{texd_ioi_path}\n")

    with open((out_dir / "info.yaml"), "w") as f:
        info = {
            "chunk": chunk,
            "chunk_patch": chunk_patch,
            "text_hash": text_hash,
            "texd_hash": texd_hash,
            "text_ioi_path": text_ioi_path,
            "texd_ioi_path": texd_ioi_path,
        }
        yaml.dump(info, f)


def chunk_from_texture_path(texture_path: Path) -> int | None:
    """Get chunk number for texture patch path, assuming a parent directory names a chunk (e.g. /chunk0/my_texture/diffuse/xxx.texture.tga)"""
    for part in texture_path.parts:
        match = re.match(r"chunk(\d+)", part)
        if match:
            return int(match.group(1))
    return None


def do_extract_single(text_ioi_path: str, config: ExtractorConfig) -> DoExtractResult:
    """Do extraction step."""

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
    has_texd = texture["texd_file"] is not None and texture["texd_file"].exists()

    print("Extracted Texure Info:")
    print(f"Chunk: {texture['chunk']} Patch: {texture['chunk_patch']}")
    print(f"TEXT Temp File: {texture['text_file']}")
    print(f"TEXD Temp File: {texture['texd_file'] if has_texd else 'N/A'}")

    out_dir = get_output_dir(config["content_out_dir"], names, texture["chunk"])

    print("Converting to TGA + Meta...")
    did_write_tga = False
    tga_file = convert_texture_to_smf(out_dir, texture)
    if tga_file:
        did_write_tga = True
        print("Successfully converted to TGA + Meta!")

        if config["auto_open_tga"]:
            os.startfile(tga_file)
    else:
        print("Did not convert!")

    shutil.rmtree(config["temp_dir"])

    if config["write_info"] and did_write_tga:
        print("Writing info file...")
        write_info_file(
            out_dir,
            texture["chunk"],
            texture["chunk_patch"],
            text_hash,
            texd_hash if has_texd else None,
            text_ioi_path,
            texd_ioi_path if has_texd else None,
        )

    return DoExtractResult(
        text_ioi_path=text_ioi_path,
        texd_ioi_path=texd_ioi_path,
        text_hash=text_hash,
        texd_hash=texd_hash if has_texd else None,
        chunk=texture["chunk"],
        chunk_patch=texture["chunk_patch"],
        tga_file=tga_file,
        is_success=did_write_tga,
        has_texd=has_texd,
    )


def run_extract() -> None:
    """Run main extract command."""
    config = load_config()

    text_ioi_path = sys.argv[1] if len(sys.argv) > 1 else None
    # text_ioi_path = "[assembly:/_pro/environment/textures/props/street_props/paris_magazine_a.texture?/diffuse_a.tex](ascolormap).pc_tex"

    if text_ioi_path:
        result = do_extract_single(text_ioi_path, config)
        print("\n\n-- Summary --")
        print_do_extract_result(result)
        sys.exit(0)

    if not config["interactive"]:
        print("Usage: extract.py <ioi_texture_path>")
        print(
            "Example: extract.py [assembly:/_pro/environment/textures/props/street_props/paris_magazine_a.texture?/diffuse_a.tex](ascolormap).pc_tex"
        )
        sys.exit(1)

    batch_mode = False
    batch = []
    while True:
        input_prompt = "IOI path (.pc_tex)"
        if batch_mode:
            input_prompt += f" [B:{len(batch)}]"

        user_input = input(input_prompt + ": ")
        if user_input.lower() == "batch" or user_input.lower() == "b":
            print(
                "Entering batch mode, input multiple IOI paths one by one, empty line to end."
            )
            batch_mode = True
            continue
        if user_input == "":
            break
        if not user_input.endswith(".pc_tex"):
            print("Input must be an IOI .pc_tex path, try again.")
            continue
        batch.append(user_input)
        if not batch_mode:
            break

    batch_results = []
    for text_ioi_path in batch:
        print("")

        try:
            result = do_extract_single(text_ioi_path, config)
            print("\n\n-- Summary --")
            print_do_extract_result(result)

            batch_results.append(result)
        except Exception as e:
            print(f"Error processing {text_ioi_path}: {e}")
            input("Press Enter to continue with next...")

    print("\n\n-- Batch Summary --")
    for result in batch_results:
        print_do_extract_result(result)
        print("\n-- --\n")


def do_check_single(
    texture_tga: Path, config: ExtractorConfig
) -> Generator[str, None, None]:
    """Run checks for a single texture.tga file, yield error messages if any issues found, otherwise nothing."""
    # print(f"Checking {texture_tga}...")

    if texture_tga.suffix.lower() != ".tga":
        print(f"Skipping non-tga file: {texture_tga}")
        yield f"Not a tga file"
        return

    texture_name = texture_tga.stem.removesuffix(".texture")
    if texture_name.count("~") == 1:
        [text_hash_by_name, texd_hash_by_name] = texture_name.split("~")
        has_texd = True
        if not text_hash_by_name or not texd_hash_by_name:
            print(
                f"Unexpected file name format for TEXT+TEXD texture: {texture_tga.stem}"
            )
            yield f"Unexpected file name format (TEXT+TEXD)"
            return
    else:
        text_hash_by_name = texture_name
        texd_hash_by_name = None
        has_texd = False
        if not text_hash_by_name:
            print(
                f"Unexpected file name format for TEXT only texture: {texture_tga.stem}"
            )
            yield f"Unexpected file name format (TEXT only)"
            return

    # print(f"Hash probe for {text_hash_by_name} (TEXT)...")
    hash_probe_results = hash_probe(text_hash_by_name, config["game_runtime_dir"])
    if len(hash_probe_results) == 0:
        print(f"No hash probe results for {text_hash_by_name}")
        yield f"Hash probe failed, hash {text_hash_by_name} not in game files?!"
        return

    # find the chunk with highest patch number, that is the one
    # the game will probably load the texture from (??)
    chunk = None
    highest_patch = -1
    for result in hash_probe_results:
        if result["resource_type"] != "TEXT":
            print(
                f"Hash probe result for {text_hash_by_name} has unexpected resource type: {result['resource_type']}"
            )
            yield f"Resource with same hash {text_hash_by_name} in chunk {result['chunk']}patch{result['patch']} has different type {result['resource_type']}"
            return

        patch = result["chunk_patch"] if result["chunk_patch"] is not None else 0
        if patch >= 300:
            # print(
            #    f"skipping modded chunk chunk{result['chunk']}patch{result['chunk_patch']} for {text_hash_by_name}"
            # )
            continue

        if patch > highest_patch:
            chunk = result["chunk"]
            highest_patch = patch
    if chunk is None:
        print(f"Could not find chunk for {text_hash_by_name}")
        yield f"Could not find chunk for {text_hash_by_name}"
        return

    # undo patch None to 0 conversion
    highest_patch = highest_patch if highest_patch > 0 else None
    # print(
    #    f"Found {text_hash_by_name} in {list(format_chunk_patch(r['chunk'], r['chunk_patch']) for r in hash_probe_results)}, latest (non-modded) in {format_chunk_patch(chunk, highest_patch)}"
    # )

    # check texture.tga is in correct chunk folder below content dir
    chunk_by_path = chunk_from_texture_path(texture_tga)
    if chunk_by_path != chunk:
        print(
            f"Chunk folder mismatch for {texture_tga}: expected chunk{chunk} but found chunk{chunk_by_path}"
        )
        yield f"Chunk folder mismatch, expected chunk{chunk} but found chunk{chunk_by_path}"

    # load info.yaml (may not exist)
    # and verify info in it matches the file name and chunk from hash probe
    # if it doesn't exist, create it with info from hash probe and file name instead
    info_yaml_file = texture_tga.parent / "info.yaml"
    if not info_yaml_file.exists():
        print(
            f"Info file not found for {texture_tga}, creating with hash probe info..."
        )
        text_ioi_path = get_ioi_path(text_hash_by_name, "TEXT", config["temp_dir"])
        if not text_ioi_path or not text_ioi_path.endswith(".pc_tex"):
            print(f"Failed to lookup IOI path for {texture_tga}")
            yield f"Failed to lookup IOI path for hash {text_hash_by_name}"
            return

        text_hash_by_path_lookup = get_ioi_hash(text_ioi_path)
        if text_hash_by_path_lookup.lower() != text_hash_by_name.lower():
            print(
                f"Hash mismatch for {texture_tga}: file name hash {text_hash_by_name} vs path lookup hash {text_hash_by_path_lookup}"
            )
            yield f"Hash mismatch for TEXT, file name hash {text_hash_by_name} vs path lookup hash {text_hash_by_path_lookup}"
            return

        if has_texd:
            texd_ioi_path = text_ioi_path.replace(".pc_tex", ".pc_mipblock1")
            texd_hash_by_path_lookup = get_ioi_hash(texd_ioi_path)
            if texd_hash_by_path_lookup.lower() != texd_hash_by_name.lower():
                print(
                    f"Hash mismatch - file name hash {texd_hash_by_name} vs path lookup hash {texd_hash_by_path_lookup}"
                )
                yield f"Hash mismatch for TEXD, file name hash {texd_hash_by_name} vs path lookup hash {texd_hash_by_path_lookup}"
                return

        write_info_file(
            texture_tga.parent,
            chunk,
            highest_patch,
            text_hash_by_name,
            texd_hash_by_name if has_texd else None,
            text_ioi_path,
            texd_ioi_path if has_texd else None,
        )
    else:
        # print(f"Info file found for {texture_tga}, validating...")
        with open(info_yaml_file, "r") as f:
            info = yaml.safe_load(f)

        if info["chunk"] != chunk:
            print(
                f"Chunk mismatch - hash probe chunk {chunk} vs info.yaml chunk {info['chunk']}"
            )
            yield f" Chunk mismatch, hash probe chunk {chunk} vs info.yaml chunk {info['chunk']}"
        if info["text_hash"] != text_hash_by_name:
            print(
                f"TEXT hash mismatch for {texture_tga}: file name hash {text_hash_by_name} vs info.yaml hash {info['text_hash']}"
            )
            yield f"TEXT hash mismatch, file name hash {text_hash_by_name} vs info.yaml hash {info['text_hash']}"
        if has_texd:
            if info["texd_hash"] != texd_hash_by_name:
                print(
                    f"TEXD hash mismatch for {texture_tga}: file name hash {texd_hash_by_name} vs info.yaml hash {info['texd_hash']}"
                )
                yield f"TEXD hash mismatch, file name hash {texd_hash_by_name} vs info.yaml hash {info['texd_hash']}"
        else:
            if info["texd_hash"] is not None:
                print(
                    f"TEXD presence mismatch for {texture_tga}: file name indicates no TEXD but info.yaml has TEXD hash {info['texd_hash']}"
                )
                yield f"TEXD presence mismatch, file name indicates no TEXD but info.yaml has TEXD hash {info['texd_hash']}"


def run_check():
    """Run check command to verify all patches are in the correct chunks."""
    config = load_config()

    check_threads = 12

    texture_tga_files = list(config["content_out_dir"].rglob("*.texture.tga"))
    error_list = []  # list[tuple[Path, list[str]]]

    if check_threads <= 1:
        i = 1
        for texture_tga in texture_tga_files:
            print(f"\n-- [{i}/{len(texture_tga_files)}] Check {texture_tga} --")
            i += 1

            errors = list(do_check_single(texture_tga, config))
            if errors:
                error_list.append((texture_tga, errors))

    else:
        i = 1

        def check_wrapper(texture_tga):
            nonlocal i
            print(f"[{i}/{len(texture_tga_files)}] {texture_tga}")
            i += 1
            return (texture_tga, list(do_check_single(texture_tga, config)))

        executor = ThreadPoolExecutor(max_workers=check_threads)
        futures = [
            executor.submit(check_wrapper, texture_tga)
            for texture_tga in texture_tga_files
        ]
        interrupted = False
        try:
            for future in as_completed(futures):
                try:
                    texture_tga, errors = future.result()
                    if errors:
                        error_list.append((texture_tga, errors))
                except Exception as e:
                    print(f"Error checking texture: {e}")
        except KeyboardInterrupt:
            interrupted = True
            for future in futures:
                future.cancel()
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        finally:
            if not interrupted:
                executor.shutdown(wait=True)

    print("\n\n-- Check Summary --")
    if len(error_list) == 0:
        print("All files passed!")
    else:
        print(f"{len(error_list)} errors found:")
        for texture_tga, errors in error_list:
            print(f"\n{texture_tga}:")
            for error in errors:
                print(f"- {error}")

    # shutil.rmtree(config["temp_dir"])
    sys.exit(0 if len(error_list) == 0 else 1)


def run_stats():
    """Run stats command to display texture statistics."""
    config = load_config()

    total_texture_count = 0
    texture_counts_by_chunk = {}  # dict[int 'chunk', int 'count']
    for chunk in range(30):  # chunks 0-29
        texture_counts_by_chunk[chunk] = 0

    texture_tga_files = list(config["content_out_dir"].rglob("*.texture.tga"))
    for texture_tga in texture_tga_files:
        chunk = chunk_from_texture_path(texture_tga)
        if chunk is not None and chunk in texture_counts_by_chunk:
            texture_counts_by_chunk[chunk] += 1
            total_texture_count += 1

    print("-- Texture Counts by Chunk --")
    for chunk, count in texture_counts_by_chunk.items():
        name, location = CHUNK_DETAILS.get(chunk)
        lrow = f"chunk{chunk} : {name}, {location}"
        print(f"{lrow.ljust(40)} - {count} textures")
    
    print(f"\nTOTAL: {total_texture_count}")


def run_launch():
    """Run launch game command."""
    config = load_config()

    print("Deploying SMF Mods...")
    deploy_start = perf_counter()
    try:
        subprocess.run(
            [str(config["smf_deploy_exe"])],
            check=True,
            cwd=config["smf_deploy_exe"].parent,
        )
    except subprocess.CalledProcessError as e:
        print(f"Failed to deploy SMF mods: {e}")
        sys.exit(1)

    deploy_end = perf_counter()
    deploy_time = deploy_end - deploy_start
    print(f"SMF Deploy took {deploy_time:.2f} seconds")

    print("Launching game...")
    try:
        subprocess.run(
            [str(config["game_exe"])], check=True, cwd=config["game_exe"].parent
        )
    except subprocess.CalledProcessError as e:
        print(f"Failed to launch game: {e}")
        sys.exit(1)


def run_texture_review():
    """Run texture review command to quickly review textures and find broken ones."""

    skip_i = 0
    max_flagged = 10

    import matplotlib.pyplot as plt
    import time

    config = load_config()

    flagged_tga_files = []
    texture_tga_files = list(config["content_out_dir"].rglob("*.texture.tga"))
    i = 0
    abort = False
    for texture_tga in texture_tga_files:
        print(f"Viewing {texture_tga}...")
        i += 1

        if i < skip_i:
            continue
        if len(flagged_tga_files) >= max_flagged:
            print(f"Reached max flagged limit of {max_flagged} at i={i}")
            break

        if not texture_tga.exists():
            print(f"File not found: {texture_tga}")
            continue

        # preview using matplotlib, (broken) alpha shows as white
        img = plt.imread(texture_tga)

        fig, ax = plt.subplots()

        # set background color to make alpha more apparent
        fig.patch.set_facecolor("hotpink")
        ax.set_facecolor("hotpink")

        ax.imshow(img)
        ax.axis("off")

        title = f"{texture_tga.parent.parent.name}\\{texture_tga.parent.name}"
        ax.set_title(
            f"{title} [{i} / {len(texture_tga_files)}] - Y = ok, N or X = flag, Q = quit",
            wrap=True,
        )

        # handle key presses
        def on_key(event):
            if event.key == "y":
                plt.close()
            elif event.key == "n" or event.key == "x":
                print(f"TGA flagged: {texture_tga}")
                flagged_tga_files.append(texture_tga)
                plt.close()
            elif event.key == "q":
                nonlocal abort
                abort = True
                plt.close()

        fig.canvas.mpl_connect("key_press_event", on_key)

        manager = plt.get_current_fig_manager()
        manager.window.state("zoomed")

        plt.show()

        if abort:
            break

    print(f"last i: {i}")
    print(f"{len(flagged_tga_files)} flagged textures")
    input("Press ENTER to continue opening flagged files...")

    # open flagged files in editor
    for tga in flagged_tga_files:
        # check for existence of TEXT~TEXD.texture.psd file in same folder
        psd_file = tga.parent / (tga.stem + ".psd")
        if psd_file.exists():
            print(f"Opening PSD for flagged TGA: {psd_file} (TGA={tga})")
            os.startfile(psd_file)
        else:
            print(f"Opening flagged TGA: {tga}")
            os.startfile(tga)

        # don't kill photoshop
        time.sleep(0.25)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "check":
        run_check()
    elif len(sys.argv) > 1 and sys.argv[1] == "stats":
        run_stats()
    elif len(sys.argv) > 1 and sys.argv[1] == "launch":
        run_launch()
    elif len(sys.argv) > 1 and sys.argv[1] == "review":
        run_texture_review()
    elif len(sys.argv) > 1 and sys.argv[1] == "loop":
        sys.argv.pop(1)
        while True:
            run_extract()
    else:
        run_extract()
