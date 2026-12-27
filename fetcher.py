import httpx
import io
import json
import os
import re
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping
from base_logger import logger


DEPRECATED_GENSHIN_ID = {
    11506: "磐岩结绿",
    11507: "凭虚",
    12505: "砥厄鱼",
    12506: "异史",
    13506: "弦主",
    15504: "阳龙之梦",
    15505: "悬黎干钩",
    15506: "破镜",
    12304: "石英大剑",
    14306: "琉珀玦",
    15306: "黑檀弓",
    13304: "「旷怨」",
    11419: "「一心传」名刀 × 3",
    11420: "「一心传」名刀 × 3",
    11421: "「一心传」名刀 × 3",
    11429: "水仙十字之剑",
}
DEPRECATED_ID = set(DEPRECATED_GENSHIN_ID.keys())

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")

SNAP_METADATA_LANGS = ["CHS", "CHT", "DE", "EN", "ES", "FR", "ID", "IT", "JP", "KR", "PT", "RU", "TH", "TR", "VI"]
SNAP_METADATA_ZIP_URL = "https://github.com/DGP-Studio/Snap.Metadata/archive/refs/heads/main.zip"
SNAP_METADATA_ZIP_PREFIX = "Snap.Metadata-main"  # Folder name inside the zip
SNAP_METADATA_BASE_ITEM_FILES = ("Weapon.json",)
SNAP_METADATA_UGC_ITEM_FILES = ("BeyondItem.json",)
# Retain the old constant for callers that imported the combined source list.
SNAP_METADATA_ITEM_FILES = SNAP_METADATA_BASE_ITEM_FILES + SNAP_METADATA_UGC_ITEM_FILES
FETCH_TIMEOUT = httpx.Timeout(120.0, connect=15.0)
FETCH_RETRIES = 5
FETCH_RETRY_BACKOFF_SECONDS = 1.0
FETCH_RETRY_STATUS_CODES = {408, 429, 500, 502, 503, 504}

STARRAIL_SOURCE_RAW_ROOT = "https://gitlab.com/Dimbreath/turnbasedgamedata/-/raw/"
STARRAIL_SOURCE_BASE_URL = STARRAIL_SOURCE_RAW_ROOT + "main/"
STARRAIL_SOURCE_COMMIT_URL = (
    "https://gitlab.com/api/v4/projects/Dimbreath%2Fturnbasedgamedata/repository/commits/main"
)
STARRAIL_SOURCE_REPOSITORY = "Dimbreath/turnbasedgamedata"
STARRAIL_LANGUAGES = ("CHS", "CHT", "DE", "EN", "ES", "FR", "ID", "JP", "KR", "PT", "RU", "TH", "VI")
STARRAIL_LANGUAGE_CODES = tuple(language.lower() for language in STARRAIL_LANGUAGES)
STARRAIL_TEXT_MAP_CHUNK_LIMIT = 32
try:
    STARRAIL_FETCH_WORKERS = max(1, min(int(os.getenv("STARRAIL_FETCH_WORKERS", "4")), 8))
except (TypeError, ValueError):
    STARRAIL_FETCH_WORKERS = 4
MAX_LOCALIZED_TEXT_LENGTH = 255
DEFAULT_FETCH_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "UIGF-API-refresh/1.0",
}


class SourceDataError(ValueError):
    """Raised when an upstream data source is unavailable or malformed."""


@dataclass(frozen=True)
class FetchResult:
    """Validated localization data and the source revision used to build it."""

    localization_dict: dict[int, dict[str, str]]
    source_metadata: dict[str, Any]


_MISSING_SOURCE_FILE = object()


def _create_http_client(headers: dict[str, str] | None = None) -> httpx.Client:
    """Create the shared client used by each data-source refresh."""
    request_headers = dict(DEFAULT_FETCH_HEADERS)
    if headers:
        request_headers.update(headers)
    return httpx.Client(
        headers=request_headers,
        timeout=FETCH_TIMEOUT,
        follow_redirects=True,
    )


def _get_with_retries(client: httpx.Client, url: str) -> httpx.Response:
    """Fetch a URL with bounded retries for transient network failures."""
    for attempt in range(1, FETCH_RETRIES + 1):
        try:
            response = client.get(url)
            status_code = getattr(response, "status_code", 200)
            if status_code in FETCH_RETRY_STATUS_CODES and attempt < FETCH_RETRIES:
                retry_after = None
                try:
                    retry_after = float(getattr(response, "headers", {}).get("Retry-After", ""))
                except (AttributeError, TypeError, ValueError):
                    pass
                delay = retry_after or FETCH_RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1))
                delay = min(max(delay, FETCH_RETRY_BACKOFF_SECONDS), 30.0)
                logger.warning(
                    "Transient HTTP %s from %s, retrying in %.1fs (%d/%d)",
                    status_code,
                    url,
                    delay,
                    attempt,
                    FETCH_RETRIES,
                )
                time.sleep(delay)
                continue
            response.raise_for_status()
            return response
        except httpx.RequestError as exc:
            if attempt >= FETCH_RETRIES:
                raise
            delay = FETCH_RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1))
            logger.warning(
                "Request to %s failed with %s, retrying in %.1fs (%d/%d)",
                url,
                exc,
                delay,
                attempt,
                FETCH_RETRIES,
            )
            time.sleep(delay)

    raise RuntimeError(f"Failed to fetch {url}")


def _get_json(client: httpx.Client, url: str):
    return _get_with_retries(client, url).json()


def _read_json_from_zip(zf: zipfile.ZipFile, path: str) -> dict | list | None:
    """Read and parse a JSON file from the zip archive."""
    try:
        with zf.open(path) as f:
            return json.load(f)
    except (KeyError, json.JSONDecodeError) as e:
        logger.error(f"Failed to read {path} from zip: {e}")
        return None


def _read_named_items_from_zip(zf: zipfile.ZipFile, path: str) -> dict[int, str]:
    """Read ``Id``/``Name`` entries from a Snap.Metadata item file."""
    item_data = _read_json_from_zip(zf, path)
    if not isinstance(item_data, list):
        return {}

    items: dict[int, str] = {}
    for item in item_data:
        if not isinstance(item, dict):
            continue

        item_name = item.get("Name", "")
        item_id = item.get("Id")
        if not item_name or item_id is None:
            continue

        try:
            item_id_int = int(item_id)
        except (TypeError, ValueError):
            logger.warning("Skipping item with invalid ID in %s: %r", path, item_id)
            continue

        if item_id_int <= 0:
            continue
        items[item_id_int] = item_name

    return items


def _merge_named_items(
    target: dict[int, str], source: Mapping[int, str], *, source_name: str
) -> None:
    """Merge item names while rejecting conflicting IDs from one game package."""
    for item_id, item_name in source.items():
        previous_name = target.get(item_id)
        if previous_name is not None and previous_name != item_name:
            raise SourceDataError(
                f"Conflicting names for item ID {item_id} in {source_name}: "
                f"{previous_name!r} != {item_name!r}"
            )
        target[item_id] = item_name


def _collect_genshin_language_items(
    zf: zipfile.ZipFile,
    lang: str,
    avatar_ids: list[str],
    *,
    item_files: tuple[str, ...] = SNAP_METADATA_ITEM_FILES,
    include_avatars: bool = True,
) -> dict[int, str]:
    """Collect translated Genshin item names for one package and language."""
    this_lang_id_to_name: dict[int, str] = {}

    for item_file in item_files:
        item_path = f"{SNAP_METADATA_ZIP_PREFIX}/Genshin/{lang}/{item_file}"
        _merge_named_items(
            this_lang_id_to_name,
            _read_named_items_from_zip(zf, item_path),
            source_name=item_path,
        )

    if include_avatars:
        for avatar_id in avatar_ids:
            avatar_path = f"{SNAP_METADATA_ZIP_PREFIX}/Genshin/{lang}/Avatar/{avatar_id}.json"
            avatar_data = _read_json_from_zip(zf, avatar_path)
            if not isinstance(avatar_data, dict):
                continue

            avatar_name = avatar_data.get("Name", "")
            avatar_id_int = avatar_data.get("Id")
            if not avatar_name or avatar_id_int is None:
                continue

            try:
                avatar_id_int = int(avatar_id_int)
            except (TypeError, ValueError):
                logger.warning("Skipping avatar with invalid ID in %s: %r", avatar_path, avatar_id_int)
                continue

            if avatar_id_int <= 0:
                continue
            _merge_named_items(
                this_lang_id_to_name,
                {avatar_id_int: avatar_name},
                source_name=avatar_path,
            )

    return this_lang_id_to_name


def _build_genshin_package_localizations(
    language_items: Mapping[str, Mapping[str, Mapping[int, str]]],
) -> dict[str, dict[int, dict[str, str]]]:
    """Build base, UGC, and combined localization maps from language data."""
    package_names = ("genshin", "ugc", "genshinfull")
    package_ids: dict[str, set[int]] = {
        package_name: set(language_items["CHS"][package_name])
        for package_name in package_names
    }
    package_localizations: dict[str, dict[int, dict[str, str]]] = {}

    for package_name in package_names:
        localization: dict[int, dict[str, str]] = {}
        for item_id in package_ids[package_name]:
            if item_id in DEPRECATED_ID:
                logger.warning("Item ID %s is deprecated, skipping...", item_id)
                continue
            localization[item_id] = {
                lang.lower(): language_items[lang][package_name].get(item_id, "")
                for lang in SNAP_METADATA_LANGS
            }
        package_localizations[package_name] = localization

    return package_localizations


def fetch_genshin_updates() -> dict[str, dict[int, dict[str, str]]]:
    """
    Fetch Genshin Impact and UGC item data from one Snap.Metadata ZIP.

    The returned mapping contains the base Genshin package, the UGC package,
    and their combined package. The ZIP is downloaded and opened only once.

    Optimization strategy:
    - Download the entire repository as a ZIP file (1 HTTP request)
    - Extract and process files in memory
    - Reuse each language pass to build three translation maps
    
    This reduces ~1600+ HTTP requests to just 1 request + local I/O operations.
    """
    if not GITHUB_TOKEN:
        raise ValueError("GITHUB_TOKEN is not set in environment variables")
    
    headers = {"Authorization": f"Bearer {GITHUB_TOKEN}"}
    
    # Step 1: Download the repository ZIP file
    logger.info("Downloading Snap.Metadata repository ZIP...")
    with _create_http_client(headers=headers) as client:
        resp = _get_with_retries(client, SNAP_METADATA_ZIP_URL)
        zip_data = resp.content
    
    logger.info(f"Downloaded ZIP file: {len(zip_data) / 1024 / 1024:.2f} MB")
    
    # Step 2: Open ZIP in memory and extract data
    language_items: dict[str, dict[str, dict[int, str]]] = {}
    
    with zipfile.ZipFile(io.BytesIO(zip_data), 'r') as zf:
        # Get avatar IDs from CHS Meta.json
        meta_path = f"{SNAP_METADATA_ZIP_PREFIX}/Genshin/CHS/Meta.json"
        meta_data = _read_json_from_zip(zf, meta_path)
        
        if not meta_data:
            raise RuntimeError("Failed to read Meta.json from ZIP")
        
        avatar_ids = [
            key.split("/")[1] 
            for key in meta_data.keys() 
            if key.startswith("Avatar/")
        ]
        logger.info(f"Found {len(avatar_ids)} avatar IDs from Meta.json")
        
        # Process each language. Base Genshin contains weapons and avatars,
        # while UGC contains BeyondItem entries. Ownership is tracked across
        # every language before the combined package is built so that an ID
        # cannot silently move between packages when one translation is absent.
        base_item_ids: set[int] = set()
        ugc_item_ids: set[int] = set()
        for lang in SNAP_METADATA_LANGS:
            base_items = _collect_genshin_language_items(
                zf,
                lang,
                avatar_ids,
                item_files=SNAP_METADATA_BASE_ITEM_FILES,
                include_avatars=True,
            )
            ugc_items = _collect_genshin_language_items(
                zf,
                lang,
                avatar_ids,
                item_files=SNAP_METADATA_UGC_ITEM_FILES,
                include_avatars=False,
            )
            overlapping_item_ids = (base_item_ids | set(base_items)) & (
                ugc_item_ids | set(ugc_items)
            )
            if overlapping_item_ids:
                raise SourceDataError(
                    "Item IDs are present in both Genshin and UGC packages: "
                    + ", ".join(str(item_id) for item_id in sorted(overlapping_item_ids))
                )
            base_item_ids.update(base_items)
            ugc_item_ids.update(ugc_items)
            full_items = dict(base_items)
            _merge_named_items(full_items, ugc_items, source_name=f"{lang} UGC package")
            language_items[lang] = {
                "genshin": base_items,
                "ugc": ugc_items,
                "genshinfull": full_items,
            }
            logger.debug(
                "Processed %s: genshin=%d, ugc=%d, genshinfull=%d",
                lang,
                len(base_items),
                len(ugc_items),
                len(full_items),
            )

    packages = _build_genshin_package_localizations(language_items)
    logger.info(
        "Fetched Genshin packages: genshin=%d, ugc=%d, genshinfull=%d",
        *(len(packages[name]) for name in ("genshin", "ugc", "genshinfull")),
    )
    return packages


def fetch_genshin_impact_update() -> dict[int, dict[str, str]]:
    """Compatibility wrapper returning the combined Genshin package."""
    return fetch_genshin_updates()["genshinfull"]


def _positive_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool):
        raise SourceDataError(f"{field_name} must be a positive integer")
    if isinstance(value, int):
        result = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        result = int(value.strip())
    else:
        raise SourceDataError(f"{field_name} must be a positive integer")
    if result <= 0:
        raise SourceDataError(f"{field_name} must be a positive integer")
    return result


def _validate_starrail_config(payload: Any, id_field: str, name_field: str) -> list[tuple[int, str]]:
    if not isinstance(payload, list) or not payload:
        raise SourceDataError(f"Star Rail {id_field} payload must be a non-empty list")

    items: list[tuple[int, str]] = []
    seen_ids: set[int] = set()
    for index, item in enumerate(payload):
        if not isinstance(item, Mapping):
            raise SourceDataError(f"Star Rail {id_field}[{index}] must be an object")
        item_id = _positive_int(item.get(id_field), f"{id_field}[{index}].{id_field}")
        if item_id in seen_ids:
            raise SourceDataError(f"Duplicate Star Rail item ID {item_id}")
        name_data = item.get(name_field)
        if not isinstance(name_data, Mapping):
            raise SourceDataError(f"{id_field}[{index}].{name_field} must be an object")
        name_hash = _positive_int(name_data.get("Hash"), f"{id_field}[{index}].{name_field}.Hash")
        seen_ids.add(item_id)
        items.append((item_id, str(name_hash)))
    return items


def _validate_text_map(
    payload: Any,
    language: str,
    required_hashes: set[str] | None = None,
) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping) or not payload:
        raise SourceDataError(f"Star Rail TextMap {language} must be a non-empty object")
    keys_to_validate = required_hashes if required_hashes is not None else payload.keys()
    for key in keys_to_validate:
        if key in payload and not isinstance(payload[key], str):
            raise SourceDataError(f"Star Rail TextMap {language} contains a non-string field")
    return payload


def _get_json_or_missing(client: httpx.Client, url: str):
    try:
        response = _get_with_retries(client, url)
    except httpx.HTTPStatusError as exc:
        if exc.response is not None and exc.response.status_code == 404:
            return _MISSING_SOURCE_FILE
        raise
    payload = response.json()
    if payload is None:
        raise SourceDataError(f"Source returned JSON null for {url}")
    return payload


def _fetch_starrail_text_map(
    client: httpx.Client,
    language: str,
    required_hashes: set[str],
    source_base_url: str,
) -> tuple[dict[str, str], list[str]]:
    """Fetch one language, handling Dimbreath's split TextMap files."""
    base_path = f"TextMap/TextMap{language}"
    canonical_url = source_base_url + f"{base_path}.json"
    payload = _get_json_or_missing(client, canonical_url)
    used_files: list[str] = []

    if payload is not _MISSING_SOURCE_FILE:
        text_map = _validate_text_map(payload, language, required_hashes)
        used_files.append(canonical_url)
    else:
        merged: dict[str, str] = {}
        for chunk_index in range(STARRAIL_TEXT_MAP_CHUNK_LIMIT):
            chunk_url = source_base_url + f"{base_path}_{chunk_index}.json"
            chunk_payload = _get_json_or_missing(client, chunk_url)
            if chunk_payload is _MISSING_SOURCE_FILE:
                if chunk_index == 0:
                    raise SourceDataError(f"No TextMap file found for {language}")
                break
            chunk = _validate_text_map(chunk_payload, f"{language}_{chunk_index}", required_hashes)
            for key, value in chunk.items():
                if key in merged and merged[key] != value:
                    raise SourceDataError(f"Conflicting TextMap value for {language}:{key}")
                merged[key] = value
            used_files.append(chunk_url)
        text_map = merged

    selected = {key: text_map[key] for key in required_hashes if key in text_map}
    if not selected:
        raise SourceDataError(f"TextMap {language} has no item names for the configured items")
    return selected, used_files


def _fetch_starrail_revision(client: httpx.Client) -> dict[str, Any]:
    revision = _get_json(client, STARRAIL_SOURCE_COMMIT_URL)
    if not isinstance(revision, Mapping):
        raise SourceDataError("Dimbreath commit response must be an object")
    commit_id = revision.get("id")
    short_id = revision.get("short_id")
    title = revision.get("title")
    committed_date = revision.get("committed_date")
    web_url = revision.get("web_url")
    if not all(isinstance(value, str) and value for value in (commit_id, short_id, title, committed_date)):
        raise SourceDataError("Dimbreath commit response is missing revision fields")
    if not re.fullmatch(r"[0-9a-fA-F]{40}", commit_id):
        raise SourceDataError("Dimbreath commit response contains an invalid revision")
    return {
        "repository": STARRAIL_SOURCE_REPOSITORY,
        "ref": "main",
        "revision": commit_id,
        "short_revision": short_id,
        "title": title,
        "committed_at": committed_date,
        "web_url": web_url if isinstance(web_url, str) else "",
    }


def _build_starrail_localization(
    item_specs: list[tuple[int, str]],
    language_maps: Mapping[str, Mapping[str, str]],
) -> dict[int, dict[str, str]]:
    localization: dict[int, dict[str, str]] = {}
    for item_id, name_hash in item_specs:
        translations = {
            language.lower(): language_maps[language].get(name_hash, "")
            for language in STARRAIL_LANGUAGES
        }
        if not translations["chs"] or not translations["en"]:
            raise SourceDataError(f"Missing CHS or EN name for Star Rail item {item_id}")
        if any(len(value) > MAX_LOCALIZED_TEXT_LENGTH for value in translations.values()):
            raise SourceDataError(f"Localized name is too long for Star Rail item {item_id}")
        localization[item_id] = translations
    if len(localization) != len(item_specs):
        raise SourceDataError("Star Rail localization payload contains duplicate item IDs")
    return localization


def fetch_starrail_update_with_metadata() -> FetchResult:
    """Fetch and validate Dimbreath data without touching local dictionaries."""
    with _create_http_client() as client:
        # Keep the small control requests sequential. GitLab applies shared
        # rate limits to the raw and API endpoints, while the TextMaps below
        # benefit from bounded parallelism.
        source_metadata = _fetch_starrail_revision(client)
        source_base_url = STARRAIL_SOURCE_RAW_ROOT + f"{source_metadata['revision']}/"
        avatar_config = _get_json(client, source_base_url + "ExcelOutput/AvatarConfig.json")
        equipment_config = _get_json(client, source_base_url + "ExcelOutput/EquipmentConfig.json")

        avatar_items = _validate_starrail_config(avatar_config, "AvatarID", "AvatarName")
        equipment_items = _validate_starrail_config(equipment_config, "EquipmentID", "EquipmentName")
        item_specs = avatar_items + equipment_items
        item_ids = [item_id for item_id, _ in item_specs]
        if len(item_ids) != len(set(item_ids)):
            raise SourceDataError("Star Rail AvatarID and EquipmentID values overlap")
        required_hashes = {name_hash for _, name_hash in item_specs}

        language_maps: dict[str, Mapping[str, str]] = {}
        source_files: dict[str, list[str]] = {}
        with ThreadPoolExecutor(max_workers=STARRAIL_FETCH_WORKERS) as executor:
            futures = {
                language: executor.submit(
                    _fetch_starrail_text_map,
                    client,
                    language,
                    required_hashes,
                    source_base_url,
                )
                for language in STARRAIL_LANGUAGES
            }
            for language in STARRAIL_LANGUAGES:
                language_map, files = futures[language].result()
                language_maps[language] = language_map
                source_files[language.lower()] = files

    localization = _build_starrail_localization(item_specs, language_maps)
    source_metadata.update(
        {
            "schema_version": 1,
            "source_url": source_base_url,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "item_count": len(localization),
            "languages": list(STARRAIL_LANGUAGE_CODES),
            "files": {
                "avatar_config": source_base_url + "ExcelOutput/AvatarConfig.json",
                "equipment_config": source_base_url + "ExcelOutput/EquipmentConfig.json",
                "text_maps": source_files,
            },
        }
    )
    return FetchResult(localization, source_metadata)


def fetch_starrail_update() -> dict[int, dict[str, str]]:
    """Backward-compatible wrapper returning only localization data."""
    return fetch_starrail_update_with_metadata().localization_dict


def fetch_zzz_update():
    target_host = "https://git.mero.moe/dimbreath/ZenlessData/raw/branch/master/"
    avatar_config_file = "FileCfg/AvatarBaseTemplateTb.json"  # agent
    weapon_config_file = "FileCfg/ItemTemplateTb.json"  # w-engine and bangboo
    resp = {}

    name_hash_id = ""
    item_id = ""

    with _create_http_client() as client:
        avatar_config_data = _get_json(client, target_host + avatar_config_file)
        weapon_config_data = _get_json(client, target_host + weapon_config_file)
        chs_dict = _get_json(client, target_host + "TextMap/TextMapTemplateTb.json")
        cht_dict = _get_json(client, target_host + "TextMap/TextMap_CHTTemplateTb.json")
        de_dict = _get_json(client, target_host + "TextMap/TextMap_DETemplateTb.json")
        en_dict = _get_json(client, target_host + "TextMap/TextMap_ENTemplateTb.json")
        es_dict = _get_json(client, target_host + "TextMap/TextMap_ESTemplateTb.json")
        fr_dict = _get_json(client, target_host + "TextMap/TextMap_FRTemplateTb.json")
        id_dict = _get_json(client, target_host + "TextMap/TextMap_IDTemplateTb.json")
        jp_dict = _get_json(client, target_host + "TextMap/TextMap_JATemplateTb.json")
        kr_dict = _get_json(client, target_host + "TextMap/TextMap_KOTemplateTb.json")
        pt_dict = _get_json(client, target_host + "TextMap/TextMap_PTTemplateTb.json")
        ru_dict = _get_json(client, target_host + "TextMap/TextMap_RUTemplateTb.json")
        th_dict = _get_json(client, target_host + "TextMap/TextMap_THTemplateTb.json")
        vi_dict = _get_json(client, target_host + "TextMap/TextMap_VITemplateTb.json")

    key_name = list(avatar_config_data.keys())
    if len(key_name) == 1:
        avatar_config_data = avatar_config_data[key_name[0]]
        for k, v in avatar_config_data[0].items():
            if v == "Avatar_Female_Size02_Anbi":
                name_hash_id = k
            if v == 1011:
                item_id = k
    if name_hash_id == "" or item_id == "":
        raise ValueError("Failed to fetch name_hash_id and item_id")
    logger.info(f"Successfully fetched name_hash_id: [{name_hash_id}] and item_id: [{item_id}] from zzz")

    key_name = list(weapon_config_data.keys())
    if len(key_name) == 1:
        weapon_config_data = weapon_config_data[key_name[0]]

    # filter weapon items
    def is_valid_weapon_item(name_hash_value: str):
        if name_hash_value.startswith("Bangboo_Name_"):
            return True
        if name_hash_value.startswith("Item_Weapon_"):
            return True
        return False
    weapon_config_data = list(filter(lambda x: is_valid_weapon_item(x[name_hash_id]), weapon_config_data))

    logger.info(f"Successfully fetched {len(avatar_config_data)} avatar items + {len(weapon_config_data)} weapon items from zzz")
    dict_list = [chs_dict, cht_dict, de_dict, en_dict, es_dict, fr_dict, id_dict,
                 jp_dict, kr_dict, pt_dict, ru_dict, th_dict, vi_dict]
    item_list = avatar_config_data + weapon_config_data
    logger.info(f"Successfully fetched {len(item_list)} items from zzz")

    for item in item_list:
        this_name_hash_id = item[name_hash_id]
        this_item_id = item[item_id]
        name_list = [
            lang_dict[this_name_hash_id] if this_name_hash_id in lang_dict.keys() else "" for
            lang_dict in dict_list
        ]
        lang_dict = {
            "chs": name_list[0],
            "cht": name_list[1],
            "de": name_list[2],
            "en": name_list[3],
            "es": name_list[4],
            "fr": name_list[5],
            "id": name_list[6],
            "jp": name_list[7],
            "kr": name_list[8],
            "pt": name_list[9],
            "ru": name_list[10],
            "th": name_list[11],
            "vi": name_list[12]
        }
        resp[this_item_id] = lang_dict
    return resp
