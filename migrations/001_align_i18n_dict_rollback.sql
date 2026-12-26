-- Roll back the column and index changes from 001_align_i18n_dict.sql.
-- The composite (game_id, item_id) primary key is retained because it is the
-- schema used by the existing SQL dump and supports multiple games safely.

START TRANSACTION;

ALTER TABLE i18n_dict
  DROP INDEX ix_i18n_dict_game_chs_text,
  DROP INDEX ix_i18n_dict_game_cht_text,
  DROP INDEX ix_i18n_dict_game_de_text,
  DROP INDEX ix_i18n_dict_game_en_text,
  DROP INDEX ix_i18n_dict_game_es_text,
  DROP INDEX ix_i18n_dict_game_fr_text,
  DROP INDEX ix_i18n_dict_game_id_text,
  DROP INDEX ix_i18n_dict_game_jp_text,
  DROP INDEX ix_i18n_dict_game_kr_text,
  DROP INDEX ix_i18n_dict_game_pt_text,
  DROP INDEX ix_i18n_dict_game_ru_text,
  DROP INDEX ix_i18n_dict_game_th_text,
  DROP INDEX ix_i18n_dict_game_vi_text,
  MODIFY chs_text TEXT NOT NULL,
  MODIFY cht_text TEXT NOT NULL,
  MODIFY de_text TEXT NOT NULL,
  MODIFY en_text TEXT NOT NULL,
  MODIFY es_text TEXT NOT NULL,
  MODIFY fr_text TEXT NOT NULL,
  MODIFY id_text TEXT NOT NULL,
  MODIFY jp_text TEXT NOT NULL,
  MODIFY kr_text TEXT NOT NULL,
  MODIFY pt_text TEXT NOT NULL,
  MODIFY ru_text TEXT NOT NULL,
  MODIFY th_text TEXT NOT NULL,
  MODIFY vi_text TEXT NOT NULL;

COMMIT;
