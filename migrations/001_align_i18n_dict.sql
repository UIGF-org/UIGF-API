-- Align an existing i18n_dict table with db/models.py and uigf_dict.sql.
-- Run this script once against the existing UIGF database.
-- A backup is recommended before changing the column types.

START TRANSACTION;

ALTER TABLE i18n_dict
  MODIFY game_id INT NOT NULL,
  MODIFY item_id BIGINT NOT NULL,
  MODIFY chs_text VARCHAR(255) NOT NULL DEFAULT '',
  MODIFY cht_text VARCHAR(255) NOT NULL DEFAULT '',
  MODIFY de_text VARCHAR(255) NOT NULL DEFAULT '',
  MODIFY en_text VARCHAR(255) NOT NULL DEFAULT '',
  MODIFY es_text VARCHAR(255) NOT NULL DEFAULT '',
  MODIFY fr_text VARCHAR(255) NOT NULL DEFAULT '',
  MODIFY id_text VARCHAR(255) NOT NULL DEFAULT '',
  MODIFY jp_text VARCHAR(255) NOT NULL DEFAULT '',
  MODIFY kr_text VARCHAR(255) NOT NULL DEFAULT '',
  MODIFY pt_text VARCHAR(255) NOT NULL DEFAULT '',
  MODIFY ru_text VARCHAR(255) NOT NULL DEFAULT '',
  MODIFY th_text VARCHAR(255) NOT NULL DEFAULT '',
  MODIFY vi_text VARCHAR(255) NOT NULL DEFAULT '',
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (game_id, item_id),
  ADD INDEX ix_i18n_dict_game_chs_text (game_id, chs_text),
  ADD INDEX ix_i18n_dict_game_cht_text (game_id, cht_text),
  ADD INDEX ix_i18n_dict_game_de_text (game_id, de_text),
  ADD INDEX ix_i18n_dict_game_en_text (game_id, en_text),
  ADD INDEX ix_i18n_dict_game_es_text (game_id, es_text),
  ADD INDEX ix_i18n_dict_game_fr_text (game_id, fr_text),
  ADD INDEX ix_i18n_dict_game_id_text (game_id, id_text),
  ADD INDEX ix_i18n_dict_game_jp_text (game_id, jp_text),
  ADD INDEX ix_i18n_dict_game_kr_text (game_id, kr_text),
  ADD INDEX ix_i18n_dict_game_pt_text (game_id, pt_text),
  ADD INDEX ix_i18n_dict_game_ru_text (game_id, ru_text),
  ADD INDEX ix_i18n_dict_game_th_text (game_id, th_text),
  ADD INDEX ix_i18n_dict_game_vi_text (game_id, vi_text);

COMMIT;
