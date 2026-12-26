-- phpMyAdmin SQL Dump
-- version 5.2.1
-- https://www.phpmyadmin.net/
--
-- Host: 127.0.0.1
-- Generation Time: Jan 06, 2025 at 03:34 PM
-- Server version: 8.0.35
-- PHP Version: 8.0.30

SET SQL_MODE = "NO_AUTO_VALUE_ON_ZERO";
START TRANSACTION;
SET time_zone = "+00:00";


/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
/*!40101 SET @OLD_CHARACTER_SET_RESULTS=@@CHARACTER_SET_RESULTS */;
/*!40101 SET @OLD_COLLATION_CONNECTION=@@COLLATION_CONNECTION */;
/*!40101 SET NAMES utf8mb4 */;

--
-- Database: `uigf`
--

-- --------------------------------------------------------

--
-- Table structure for table `i18n_dict`
--

CREATE TABLE `i18n_dict` (
  `game_id` int NOT NULL,
  `item_id` bigint NOT NULL,
  `chs_text` varchar(255) NOT NULL DEFAULT '',
  `cht_text` varchar(255) NOT NULL DEFAULT '',
  `de_text` varchar(255) NOT NULL DEFAULT '',
  `en_text` varchar(255) NOT NULL DEFAULT '',
  `es_text` varchar(255) NOT NULL DEFAULT '',
  `fr_text` varchar(255) NOT NULL DEFAULT '',
  `id_text` varchar(255) NOT NULL DEFAULT '',
  `jp_text` varchar(255) NOT NULL DEFAULT '',
  `kr_text` varchar(255) NOT NULL DEFAULT '',
  `pt_text` varchar(255) NOT NULL DEFAULT '',
  `ru_text` varchar(255) NOT NULL DEFAULT '',
  `th_text` varchar(255) NOT NULL DEFAULT '',
  `vi_text` varchar(255) NOT NULL DEFAULT ''
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

--
-- Indexes for dumped tables
--

--
-- Indexes for table `i18n_dict`
--
ALTER TABLE `i18n_dict`
  ADD PRIMARY KEY (`game_id`,`item_id`),
  ADD KEY `ix_i18n_dict_game_chs_text` (`game_id`,`chs_text`),
  ADD KEY `ix_i18n_dict_game_cht_text` (`game_id`,`cht_text`),
  ADD KEY `ix_i18n_dict_game_de_text` (`game_id`,`de_text`),
  ADD KEY `ix_i18n_dict_game_en_text` (`game_id`,`en_text`),
  ADD KEY `ix_i18n_dict_game_es_text` (`game_id`,`es_text`),
  ADD KEY `ix_i18n_dict_game_fr_text` (`game_id`,`fr_text`),
  ADD KEY `ix_i18n_dict_game_id_text` (`game_id`,`id_text`),
  ADD KEY `ix_i18n_dict_game_jp_text` (`game_id`,`jp_text`),
  ADD KEY `ix_i18n_dict_game_kr_text` (`game_id`,`kr_text`),
  ADD KEY `ix_i18n_dict_game_pt_text` (`game_id`,`pt_text`),
  ADD KEY `ix_i18n_dict_game_ru_text` (`game_id`,`ru_text`),
  ADD KEY `ix_i18n_dict_game_th_text` (`game_id`,`th_text`),
  ADD KEY `ix_i18n_dict_game_vi_text` (`game_id`,`vi_text`);
COMMIT;

/*!40101 SET CHARACTER_SET_CLIENT=@OLD_CHARACTER_SET_CLIENT */;
/*!40101 SET CHARACTER_SET_RESULTS=@OLD_CHARACTER_SET_RESULTS */;
/*!40101 SET COLLATION_CONNECTION=@OLD_COLLATION_CONNECTION */;
