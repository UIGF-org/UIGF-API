import httpx
import io
import json
import os
import time
import zipfile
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
SNAP_METADATA_ITEM_FILES = ("Weapon.json", "BeyondItem.json")
FETCH_TIMEOUT = httpx.Timeout(120.0, connect=15.0)
FETCH_RETRIES = 3
FETCH_RETRY_BACKOFF_SECONDS = 0.5
FETCH_RETRY_STATUS_CODES = {408, 429, 500, 502, 503, 504}


def _create_http_client(headers: dict[str, str] | None = None) -> httpx.Client:
    """Create the shared client used by each data-source refresh."""
    return httpx.Client(
        headers=headers,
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
                delay = FETCH_RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1))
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


def _collect_genshin_language_items(
    zf: zipfile.ZipFile, lang: str, avatar_ids: list[str]
) -> dict[int, str]:
    """Collect translated Genshin item names for one language."""
    this_lang_id_to_name: dict[int, str] = {}

    for item_file in SNAP_METADATA_ITEM_FILES:
        item_path = f"{SNAP_METADATA_ZIP_PREFIX}/Genshin/{lang}/{item_file}"
        this_lang_id_to_name.update(_read_named_items_from_zip(zf, item_path))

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
        this_lang_id_to_name[avatar_id_int] = avatar_name

    return this_lang_id_to_name


def fetch_genshin_impact_update():
    """
    Fetch Genshin Impact item data from Snap.Metadata.
    
    Optimization strategy:
    - Download the entire repository as a ZIP file (1 HTTP request)
    - Extract and process files in memory
    - Merge weapon, BeyondItem, and avatar metadata into one translation map
    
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
    id_to_name: dict[str, dict[int, str]] = {}
    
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
        
        # Process each language
        for lang in SNAP_METADATA_LANGS:
            this_lang_id_to_name = _collect_genshin_language_items(zf, lang, avatar_ids)
            id_to_name[lang] = this_lang_id_to_name
            logger.debug(f"Processed {lang}: {len(this_lang_id_to_name)} items")
    
    # Step 3: Build response
    all_item_ids = id_to_name["CHS"].keys()
    logger.info(f"Fetched total {len(all_item_ids)} unique item IDs from Genshin Impact Snap.Metadata")
    
    resp = {}
    for item_id in all_item_ids:
        if item_id in DEPRECATED_ID:
            logger.warning(f"Item ID {item_id} is deprecated, skipping...")
            continue
        lang_dict = {}
        for lang in SNAP_METADATA_LANGS:
            item_name = id_to_name[lang].get(item_id, "")
            lang_code = lang.lower()
            lang_dict[lang_code] = item_name
        resp[item_id] = lang_dict
    
    return resp


def fetch_starrail_update():
    target_host = "https://gitlab.com/Dimbreath/turnbasedgamedata/-/raw/main/"
    avatar_config_file = "ExcelOutput/AvatarConfig.json"
    weapon_config_file = "ExcelOutput/EquipmentConfig.json"
    resp = {}

    with _create_http_client() as client:
        avatar_config_data = _get_json(client, target_host + avatar_config_file)
        weapon_config_data = _get_json(client, target_host + weapon_config_file)
        chs_dict = _get_json(client, target_host + "TextMap/TextMapCHS.json")
        cht_dict = _get_json(client, target_host + "TextMap/TextMapCHT.json")
        de_dict = _get_json(client, target_host + "TextMap/TextMapDE.json")
        en_dict = _get_json(client, target_host + "TextMap/TextMapEN.json")
        es_dict = _get_json(client, target_host + "TextMap/TextMapES.json")
        fr_dict = _get_json(client, target_host + "TextMap/TextMapFR.json")
        id_dict = _get_json(client, target_host + "TextMap/TextMapID.json")
        jp_dict = _get_json(client, target_host + "TextMap/TextMapJP.json")
        kr_dict = _get_json(client, target_host + "TextMap/TextMapKR.json")
        pt_dict = _get_json(client, target_host + "TextMap/TextMapPT.json")
        ru_dict = _get_json(client, target_host + "TextMap/TextMapRU.json")
        th_dict = _get_json(client, target_host + "TextMap/TextMapTH.json")
        vi_dict = _get_json(client, target_host + "TextMap/TextMapVI.json")
    dict_list = [chs_dict, cht_dict, de_dict, en_dict, es_dict, fr_dict, id_dict,
                 jp_dict, kr_dict, pt_dict, ru_dict, th_dict, vi_dict]
    item_list = avatar_config_data + weapon_config_data

    try:
        for file in os.listdir("dict/starrail"):
            os.remove("dict/starrail/" + file)
    except FileNotFoundError:
        pass

    for item in item_list:
        if "AvatarID" in item:
            this_name_hash_id = str(item["AvatarName"]["Hash"])
            this_item_id = int(item["AvatarID"])
        elif "EquipmentID" in item:
            this_name_hash_id = str(item["EquipmentName"]["Hash"])
            this_item_id = int(item["EquipmentID"])
        else:
            raise ValueError(f"Unknown item type: {item}")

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

    try:
        for file in os.listdir("dict/zzz"):
            os.remove("dict/zzz/" + file)
    except FileNotFoundError:
        pass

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
