from .mysql_db import Base
from sqlalchemy import BigInteger, Column, Index, Integer, PrimaryKeyConstraint, String

# ------------------------------------------------------------------------
# MODEL DECLARATIONS
# ------------------------------------------------------------------------


class I18nDict(Base):
    """
    Reflects the i18n_dict table with the following columns:
    game_id, item_id, chs_text, cht_text, de_text, en_text, es_text,
    fr_text, id_text, jp_text, kr_text, pt_text, ru_text, th_text, vi_text
    """
    __tablename__ = "i18n_dict"

    game_id = Column(Integer, nullable=False)
    item_id = Column(BigInteger, nullable=False)

    chs_text = Column(String(255), nullable=False, default="")
    cht_text = Column(String(255), nullable=False, default="")
    de_text = Column(String(255), nullable=False, default="")
    en_text = Column(String(255), nullable=False, default="")
    es_text = Column(String(255), nullable=False, default="")
    fr_text = Column(String(255), nullable=False, default="")
    id_text = Column(String(255), nullable=False, default="")
    jp_text = Column(String(255), nullable=False, default="")
    kr_text = Column(String(255), nullable=False, default="")
    pt_text = Column(String(255), nullable=False, default="")
    ru_text = Column(String(255), nullable=False, default="")
    th_text = Column(String(255), nullable=False, default="")
    vi_text = Column(String(255), nullable=False, default="")

    __table_args__ = (
        # Keep the ORM aligned with the existing SQL schema.
        PrimaryKeyConstraint("game_id", "item_id"),
        Index("ix_i18n_dict_game_chs_text", "game_id", "chs_text"),
        Index("ix_i18n_dict_game_cht_text", "game_id", "cht_text"),
        Index("ix_i18n_dict_game_de_text", "game_id", "de_text"),
        Index("ix_i18n_dict_game_en_text", "game_id", "en_text"),
        Index("ix_i18n_dict_game_es_text", "game_id", "es_text"),
        Index("ix_i18n_dict_game_fr_text", "game_id", "fr_text"),
        Index("ix_i18n_dict_game_id_text", "game_id", "id_text"),
        Index("ix_i18n_dict_game_jp_text", "game_id", "jp_text"),
        Index("ix_i18n_dict_game_kr_text", "game_id", "kr_text"),
        Index("ix_i18n_dict_game_pt_text", "game_id", "pt_text"),
        Index("ix_i18n_dict_game_ru_text", "game_id", "ru_text"),
        Index("ix_i18n_dict_game_th_text", "game_id", "th_text"),
        Index("ix_i18n_dict_game_vi_text", "game_id", "vi_text"),
    )
