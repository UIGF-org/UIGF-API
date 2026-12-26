from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError, PendingRollbackError
from sqlalchemy import insert
import json
import redis
from db.models import I18nDict
from typing import Dict, Optional
from base_logger import logger
from api_config import game_name_id_map


def get_game_id_by_name(this_game_name: str) -> Optional[int]:
    return game_name_id_map.get(this_game_name)


def get_lang_column(lang: str):
    """
    Map from short-code to I18nDict property.
    """
    mapper = {
        "chs": I18nDict.chs_text,
        "cht": I18nDict.cht_text,
        "de": I18nDict.de_text,
        "en": I18nDict.en_text,
        "es": I18nDict.es_text,
        "fr": I18nDict.fr_text,
        "id": I18nDict.id_text,
        "jp": I18nDict.jp_text,
        "kr": I18nDict.kr_text,
        "pt": I18nDict.pt_text,
        "ru": I18nDict.ru_text,
        "th": I18nDict.th_text,
        "vi": I18nDict.vi_text,
    }
    return mapper.get(lang)


def clear_game_data(db: Session, game_id: int, *, commit: bool = True):
    """
    Delete old data from i18n_dict for a given game_id.

    Any error during deletion will trigger a rollback to clear the session state.
    """
    try:
        # Use synchronize_session=False for performance when deleting
        db.query(I18nDict).filter(I18nDict.game_id == game_id).delete(synchronize_session=False)
        if commit:
            db.commit()
    except (SQLAlchemyError, PendingRollbackError) as e:
        logger.error(f"Error clearing game data: {e}")
        db.rollback()  # ensure the session is cleared of the failed transaction
        raise RuntimeError(f"Error clearing game data: {e}")


def insert_localization_data(
        db: Session,
        redis_client: Optional[redis.Redis],
        game_id: int,
        localization_dict: Dict[str, Dict[str, str]],
        *,
        commit: bool = True,
        cache: bool = True,
):
    """
    Insert data into i18n_dict.

    The localization_dict should be of the form:
      { item_id: { 'en': 'some text', 'chs': '中文', ...}, ... }

    This function first groups all entries into one transaction. If an error occurs,
    it will rollback the entire transaction before raising an error. Once the SQL
    operations succeed, the same data is cached in Redis.
    """
    # Prepare plain mappings so SQLAlchemy can use one bulk INSERT statement.
    i18n_entries = []
    for item_id, translation in localization_dict.items():
        i18n_entries.append({
            "game_id": game_id,
            "item_id": item_id,
            "chs_text": translation.get("chs", ""),
            "cht_text": translation.get("cht", ""),
            "de_text": translation.get("de", ""),
            "en_text": translation.get("en", ""),
            "es_text": translation.get("es", ""),
            "fr_text": translation.get("fr", ""),
            "id_text": translation.get("id", ""),
            "jp_text": translation.get("jp", ""),
            "kr_text": translation.get("kr", ""),
            "pt_text": translation.get("pt", ""),
            "ru_text": translation.get("ru", ""),
            "th_text": translation.get("th", ""),
            "vi_text": translation.get("vi", ""),
        })

    # Insert all entries in one transaction.
    try:
        db.execute(insert(I18nDict), i18n_entries)
        if commit:
            db.commit()
    except (SQLAlchemyError, PendingRollbackError) as e:
        logger.error(f"Error inserting localization data: {e}")
        db.rollback()  # reset the session state
        raise RuntimeError(f"Error inserting localization data: {e}")

    logger.info(f"Inserted {len(i18n_entries)} rows into i18n_dict, task finished.")

    if cache and redis_client is not None:
        cache_localization_data(redis_client, game_id, localization_dict)


def cache_localization_data(
        redis_client: redis.Redis,
        game_id: int,
        localization_dict: Dict[str, Dict[str, str]],
):
    """Write translations to Redis without making Redis part of the DB transaction."""
    try:
        pipe = redis_client.pipeline(transaction=False)
        languages = ("chs", "cht", "de", "en", "es", "fr", "id", "jp", "kr", "pt", "ru", "th", "vi")
        sorted_items = sorted(
            localization_dict.items(),
            key=lambda entry: (int(entry[0]) if str(entry[0]).isdigit() else float("inf"), str(entry[0])),
        )
        for item_id, translation in sorted_items:
            data_dict = {
                f"{lang}_text": translation.get(lang, "")
                for lang in languages
            }
            redis_key = f"uigf:game-{game_id}:{item_id}"
            pipe.set(redis_key, json.dumps(data_dict, ensure_ascii=False))
            for lang in languages:
                text = translation.get(lang, "")
                if text:
                    name_key = f"uigf:game-{game_id}:name:{lang}:{text}"
                    pipe.setnx(name_key, str(item_id))
        pipe.execute()
        logger.info("All inserted entries have been cached in Redis.")
    except Exception as e:
        logger.error("Error caching data in Redis: %s", e)


def invalidate_game_cache(redis_client: redis.Redis, game_id: int):
    """Remove all cached translations for one game, best effort."""
    try:
        keys = list(redis_client.scan_iter(match=f"uigf:game-{game_id}:*"))
        if keys:
            redis_client.delete(*keys)
    except Exception as e:
        logger.error("Error invalidating Redis cache for game %s: %s", game_id, e)
