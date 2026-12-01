#!/usr/bin/env python3
"""Build the movie_frame catalog from Wikimedia Commons stills.

This is a local content pipeline, not a runtime dependency. It discovers
film categories, filters likely scene stills, verifies licenses through
Commons imageinfo metadata, downloads images, strips/re-encodes them as
opaque JPEG assets, and writes content/events/movie_frame.json plus
assets/events/movie_frame/*.jpg.

Usage (from repo root):
    python tools/build_movie_frame_catalog.py --limit 0 --per-film 2
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import html
import io
import json
import re
import sys
import threading
import time
import urllib.parse
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from services.event_types.movie_frame import (  # noqa: E402
    GENRE_LABELS, GENRES, normalize,
)

CATALOG_PATH = ROOT / "content" / "events" / "movie_frame.json"
ASSET_ROOT = ROOT / "tools" / "tmp_movie_frame_contract_assets"

API = "https://commons.wikimedia.org/w/api.php"
UA = {"User-Agent": "tournament-draft-bot/1.0 (movie_frame content build; contact: local)"}
BAD_NAME = re.compile(
    r"poster|lobby|window.?card|trailer|teaser|logo|advert|pressbook|theater|cinema|"
    r"marquee|premiere|costume|portrait|headshot|promotional|pamphlet|program|playbill|"
    r"ticket|brochure|sticker|cover|book|map|scene still|photo|photograph|still life|"
    r"screenshot|caricature|score|sheet music|audio|video|webm|ogv|tif|pdf|svg|png$|gif$|"
    r"script|screenplay|storyboard|frame by frame|exhibition|screening|photos|photographs|"
    r"кино|театр|сеанс|показ|афиша|маркиз",
    re.I,
)
BAD_DESC = re.compile(
    r"poster|lobby|window card|trailer|teaser|advert|pressbook|theater|cinema|"
    r"marquee|premiere|costume|portrait|headshot|promotional|pamphlet|program|playbill|"
    r"ticket|brochure|sticker|cover|book|map|scene still|photo of|publicity photo|posters|"
    r"in theatres|title card|intertitle|title screen|logo|caricature|score|sheet music|"
    r"script|screenplay|storyboard|frame by frame|exhibition|screening|photos|photographs|"
    r"photograph|photo was taken|location where|filming location|was filmed|cemetery|chapel|"
    r"museum|exhibit|кинотеатр|кино|театр|сеанс|показ|афиша|маркиз|выставка|фестиваль",
    re.I,
)
GOOD_NAME = re.compile(r"still|scene|frame|screenshot| - \d+|\b\d{1,2}\b|part\s*\d+|shot\s*\d+", re.I)
GOOD_NAME_STRICT = re.compile(r"still|scene|frame|screenshot", re.I)
GOOD_DESC = re.compile(r"\b(still|scene|frame|screenshot)\b", re.I)
GOOD_DESC_STRICT = re.compile(r"\b(still|scene|frame|screenshot)\b", re.I)
BAD_LICENSE = re.compile(r"copyright|fair use|non-free|\bnc\b|\bnd\b|by-nc|no derivative|all rights", re.I)
GOOD_LICENSE = re.compile(r"public domain|\bpd\b|cc0|cc[ -]?by|creative commons", re.I)

# en = search/category title hint, year = release year used in the public
# prompt, genre/difficulty feed settings weights, ru = canonical answer when
# confident; otherwise the script falls back to the English title.
CANDIDATES = [
    # --- silent era / early sound -------------------------------------
    {"en": "The General", "year": 1926, "genre": "comedy", "difficulty": "easy", "ru": "Генерал"},
    {"en": "Way Down East", "year": 1920, "genre": "drama", "difficulty": "medium", "ru": "На краю пропасти"},
    {"en": "The Mark of Zorro", "year": 1920, "genre": "adventure", "difficulty": "medium", "ru": "Метка Зорро"},
    {"en": "Orphans of the Storm", "year": 1921, "genre": "drama", "difficulty": "medium"},
    {"en": "The Kid", "year": 1921, "genre": "comedy", "difficulty": "easy", "ru": "Малыш"},
    {"en": "Nosferatu", "year": 1922, "genre": "horror", "difficulty": "medium", "ru": "Носферату"},
    {"en": "The Phantom of the Opera", "year": 1925, "genre": "horror", "difficulty": "easy", "ru": "Призрак Оперы"},
    {"en": "Ben-Hur", "year": 1925, "genre": "epic", "difficulty": "easy", "ru": "Бен-Гур"},
    {"en": "The Gold Rush", "year": 1925, "genre": "comedy", "difficulty": "easy", "ru": "Золотая лихорадка"},
    {"en": "The Navigator", "year": 1924, "genre": "comedy", "difficulty": "medium"},
    {"en": "The Iron Mask", "year": 1929, "genre": "adventure", "difficulty": "hard"},
    {"en": "7th Heaven", "year": 1927, "genre": "romance", "difficulty": "medium"},
    {"en": "Wings", "year": 1927, "genre": "war", "difficulty": "hard"},
    {"en": "The Wind", "year": 1928, "genre": "drama", "difficulty": "hard"},
    {"en": "Street Angel", "year": 1928, "genre": "drama", "difficulty": "hard"},
    {"en": "The Last Command", "year": 1928, "genre": "drama", "difficulty": "hard"},
    {"en": "The Big Parade", "year": 1925, "genre": "war", "difficulty": "medium"},
    {"en": "The Covered Wagon", "year": 1923, "genre": "western", "difficulty": "hard"},
    {"en": "The Four Horsemen of the Apocalypse", "year": 1921, "genre": "war", "difficulty": "hard"},
    {"en": "The Ten Commandments", "year": 1923, "genre": "epic", "difficulty": "medium"},
    {"en": "The Hunchback of Notre Dame", "year": 1923, "genre": "drama", "difficulty": "medium"},
    {"en": "The Thief of Bagdad", "year": 1924, "genre": "adventure", "difficulty": "medium", "ru": "Вор Багдада"},
    {"en": "The Lost World", "year": 1925, "genre": "adventure", "difficulty": "medium"},
    {"en": "The Great Gatsby", "year": 1926, "genre": "drama", "difficulty": "medium"},
    {"en": "The Black Pirate", "year": 1926, "genre": "adventure", "difficulty": "medium"},
    {"en": "Flesh and the Devil", "year": 1926, "genre": "drama", "difficulty": "hard"},
    {"en": "Metropolis", "year": 1927, "genre": "sci-fi", "difficulty": "easy", "ru": "Метрополис"},
    {"en": "The Cabinet of Dr. Caligari", "year": 1920, "genre": "horror", "difficulty": "hard", "ru": "Кабинет доктора Калигари"},
    {"en": "The Golem", "year": 1920, "genre": "horror", "difficulty": "hard", "ru": "Голем"},
    {"en": "Tarzan of the Apes", "year": 1918, "genre": "adventure", "difficulty": "easy", "ru": "Тарзан"},
    {"en": "The Adventures of Sherlock Holmes", "year": 1919, "genre": "mystery", "difficulty": "medium", "ru": "Приключения Шерлока Холмса"},
    {"en": "The Sheik", "year": 1921, "genre": "romance", "difficulty": "hard"},
    {"en": "The Three Musketeers", "year": 1921, "genre": "adventure", "difficulty": "medium", "ru": "Три мушкетёра"},
    {"en": "Robin Hood", "year": 1922, "genre": "adventure", "difficulty": "medium", "ru": "Робин Гуд"},
    {"en": "Sherlock Holmes", "year": 1922, "genre": "mystery", "difficulty": "medium", "ru": "Шерлок Холмс"},
    # --- 1930s ---------------------------------------------------------
    {"en": "The Divorcee", "year": 1930, "genre": "drama", "difficulty": "hard"},
    {"en": "All Quiet on the Western Front", "year": 1930, "genre": "war", "difficulty": "medium", "ru": "На западном фронте без перемен"},
    {"en": "Animal Crackers", "year": 1930, "genre": "comedy", "difficulty": "medium"},
    {"en": "The Front Page", "year": 1931, "genre": "comedy", "difficulty": "hard"},
    {"en": "Dracula", "year": 1931, "genre": "horror", "difficulty": "easy", "ru": "Дракула"},
    {"en": "Frankenstein", "year": 1931, "genre": "horror", "difficulty": "easy", "ru": "Франкенштейн"},
    {"en": "The Public Enemy", "year": 1931, "genre": "crime", "difficulty": "hard"},
    {"en": "The Maltese Falcon", "year": 1931, "genre": "mystery", "difficulty": "medium", "ru": "Мальтийский сокол"},
    {"en": "Scarface", "year": 1932, "genre": "crime", "difficulty": "medium"},
    {"en": "The Most Dangerous Game", "year": 1932, "genre": "thriller", "difficulty": "medium", "ru": "Самая опасная игра"},
    {"en": "White Zombie", "year": 1932, "genre": "horror", "difficulty": "hard", "ru": "Белый зомби"},
    {"en": "Freaks", "year": 1932, "genre": "horror", "difficulty": "hard", "ru": "Уродцы"},
    {"en": "Red Dust", "year": 1932, "genre": "romance", "difficulty": "hard"},
    {"en": "The Sign of the Cross", "year": 1932, "genre": "epic", "difficulty": "hard"},
    {"en": "Grand Hotel", "year": 1932, "genre": "drama", "difficulty": "medium", "ru": "Гранд-отель"},
    {"en": "Trouble in Paradise", "year": 1932, "genre": "comedy", "difficulty": "hard"},
    {"en": "Blonde Venus", "year": 1932, "genre": "comedy", "difficulty": "hard"},
    {"en": "Shanghai Express", "year": 1932, "genre": "adventure", "difficulty": "hard", "ru": "Шанхайский экспресс"},
    {"en": "Island of Lost Souls", "year": 1932, "genre": "horror", "difficulty": "hard", "ru": "Остров потерянных душ"},
    {"en": "The Mummy", "year": 1932, "genre": "horror", "difficulty": "medium", "ru": "Мумия"},
    {"en": "Mystery of the Wax Museum", "year": 1933, "genre": "horror", "difficulty": "hard"},
    {"en": "It Happened One Night", "year": 1934, "genre": "comedy", "difficulty": "easy", "ru": "Это случилось однажды ночью"},
    {"en": "The Thin Man", "year": 1934, "genre": "mystery", "difficulty": "medium", "ru": "Тонкий человек"},
    {"en": "My Man Godfrey", "year": 1936, "genre": "comedy", "difficulty": "medium"},
    {"en": "A Star Is Born", "year": 1937, "genre": "musical", "difficulty": "easy", "ru": "Звезда родилась"},
    {"en": "Stage Door", "year": 1937, "genre": "drama", "difficulty": "hard"},
    {"en": "You Can't Take It with You", "year": 1938, "genre": "comedy", "difficulty": "medium"},
    {"en": "Mr. Smith Goes to Washington", "year": 1939, "genre": "drama", "difficulty": "medium", "ru": "Мистер Смит едет в Вашингтон"},
    {"en": "Goodbye, Mr. Chips", "year": 1939, "genre": "drama", "difficulty": "medium", "ru": "Прощай, мистер Чипс"},
    {"en": "Young Mr. Lincoln", "year": 1939, "genre": "drama", "difficulty": "hard", "ru": "Юный мистер Линкольн"},
    {"en": "Wuthering Heights", "year": 1939, "genre": "romance", "difficulty": "medium", "ru": "Грозовой перевал"},
    {"en": "Stagecoach", "year": 1939, "genre": "western", "difficulty": "easy", "ru": "Дилижанс"},
    {"en": "The Hunchback of Notre Dame", "year": 1939, "genre": "drama", "difficulty": "medium", "ru": "Горбун из Нотр-Дама"},
    {"en": "The Women", "year": 1939, "genre": "comedy", "difficulty": "hard"},
    {"en": "Ninotchka", "year": 1939, "genre": "comedy", "difficulty": "medium", "ru": "Ниночка"},
    {"en": "Confessions of a Nazi Spy", "year": 1939, "genre": "thriller", "difficulty": "hard"},
    {"en": "Of Mice and Men", "year": 1939, "genre": "drama", "difficulty": "medium"},
    {"en": "Son of Frankenstein", "year": 1939, "genre": "horror", "difficulty": "medium", "ru": "Сын Франкенштейна"},
    # --- 1940s ---------------------------------------------------------
    {"en": "The Grapes of Wrath", "year": 1940, "genre": "drama", "difficulty": "hard"},
    {"en": "His Girl Friday", "year": 1940, "genre": "comedy", "difficulty": "hard"},
    {"en": "The Philadelphia Story", "year": 1940, "genre": "comedy", "difficulty": "medium", "ru": "Филадельфийская история"},
    {"en": "The Great Dictator", "year": 1940, "genre": "satire", "difficulty": "easy", "ru": "Великий диктатор"},
    {"en": "The Mark of Zorro", "year": 1940, "genre": "adventure", "difficulty": "medium", "ru": "Метка Зорро"},
    {"en": "The Letter", "year": 1940, "genre": "drama", "difficulty": "hard"},
    {"en": "The Westerner", "year": 1940, "genre": "western", "difficulty": "hard"},
    {"en": "The Ghost Breakers", "year": 1940, "genre": "comedy", "difficulty": "hard"},
    {"en": "The Invisible Man Returns", "year": 1940, "genre": "horror", "difficulty": "hard", "ru": "Возвращение невидимки"},
    {"en": "The Mummy's Hand", "year": 1940, "genre": "horror", "difficulty": "hard", "ru": "Рука мумии"},
    {"en": "The Wolf Man", "year": 1941, "genre": "horror", "difficulty": "medium", "ru": "Человек-волк"},
    {"en": "The Ghost of Frankenstein", "year": 1942, "genre": "horror", "difficulty": "hard", "ru": "Призрак Франкенштейна"},
    {"en": "The Mummy's Tomb", "year": 1942, "genre": "horror", "difficulty": "hard", "ru": "Гробница мумии"},
    {"en": "Frankenstein Meets the Wolf Man", "year": 1943, "genre": "horror", "difficulty": "hard", "ru": "Франкенштейн встречает Человека-волка"},
    {"en": "The Mad Monster", "year": 1942, "genre": "horror", "difficulty": "hard"},
    {"en": "The Mad Ghoul", "year": 1943, "genre": "horror", "difficulty": "hard"},
    {"en": "The Ape", "year": 1940, "genre": "horror", "difficulty": "hard"},
    {"en": "House of Dracula", "year": 1945, "genre": "horror", "difficulty": "hard", "ru": "Дом Дракулы"},
    {"en": "The Mummy's Ghost", "year": 1944, "genre": "horror", "difficulty": "hard", "ru": "Призрак мумии"},
    {"en": "The Mummy's Curse", "year": 1944, "genre": "horror", "difficulty": "hard", "ru": "Проклятие мумии"},
    {"en": "Abbott and Costello Meet Frankenstein", "year": 1948, "genre": "comedy", "difficulty": "medium"},
    {"en": "Experiment Perilous", "year": 1944, "genre": "thriller", "difficulty": "hard"},
    {"en": "The Uninvited", "year": 1944, "genre": "horror", "difficulty": "hard"},
    {"en": "Laura", "year": 1944, "genre": "noir", "difficulty": "medium", "ru": "Лаура"},
    {"en": "Gaslight", "year": 1944, "genre": "thriller", "difficulty": "medium", "ru": "Газлайт"},
    {"en": "The Lodger", "year": 1944, "genre": "thriller", "difficulty": "hard"},
    {"en": "The Woman in the Window", "year": 1944, "genre": "noir", "difficulty": "hard"},
    {"en": "None But the Lonely Heart", "year": 1944, "genre": "drama", "difficulty": "hard"},
    {"en": "The Seventh Cross", "year": 1944, "genre": "war", "difficulty": "hard"},
    {"en": "House of Frankenstein", "year": 1944, "genre": "horror", "difficulty": "medium", "ru": "Дом Франкенштейна"},
    {"en": "And Then There Were None", "year": 1945, "genre": "mystery", "difficulty": "medium", "ru": "Десять негритят"},
    {"en": "Hangover Square", "year": 1945, "genre": "thriller", "difficulty": "hard"},
    {"en": "The Corn Is Green", "year": 1945, "genre": "drama", "difficulty": "hard"},
    {"en": "Anchors Aweigh", "year": 1945, "genre": "musical", "difficulty": "hard"},
    {"en": "The Bells of St. Mary's", "year": 1945, "genre": "drama", "difficulty": "hard"},
    {"en": "Christmas in Connecticut", "year": 1945, "genre": "comedy", "difficulty": "medium"},
    {"en": "The Body Snatcher", "year": 1945, "genre": "horror", "difficulty": "hard"},
    {"en": "Dead of Night", "year": 1945, "genre": "horror", "difficulty": "hard"},
    {"en": "Mildred Pierce", "year": 1945, "genre": "noir", "difficulty": "hard"},
    {"en": "The Lost Weekend", "year": 1945, "genre": "drama", "difficulty": "medium"},
    {"en": "Spellbound", "year": 1945, "genre": "thriller", "difficulty": "medium"},
    {"en": "Leave Her to Heaven", "year": 1945, "genre": "noir", "difficulty": "hard"},
    {"en": "Rome Open City", "year": 1945, "genre": "war", "difficulty": "hard", "ru": "Рим, открытый город"},
    {"en": "Paisà", "year": 1946, "genre": "war", "difficulty": "hard"},
    {"en": "The Killers", "year": 1946, "genre": "noir", "difficulty": "medium", "ru": "Убийцы"},
    {"en": "The Stranger", "year": 1946, "genre": "noir", "difficulty": "medium"},
    {"en": "It's a Wonderful Life", "year": 1946, "genre": "fantasy", "difficulty": "easy", "ru": "Эта прекрасная жизнь"},
    {"en": "The Postman Always Rings Twice", "year": 1946, "genre": "noir", "difficulty": "medium", "ru": "Почтальон всегда звонит дважды"},
    {"en": "The Razor's Edge", "year": 1946, "genre": "drama", "difficulty": "hard"},
    {"en": "The Locket", "year": 1946, "genre": "noir", "difficulty": "hard"},
    {"en": "Humoresque", "year": 1946, "genre": "musical", "difficulty": "hard"},
    {"en": "Letter from an Unknown Woman", "year": 1948, "genre": "romance", "difficulty": "hard", "ru": "Письмо незнакомки"},
    {"en": "Johnny Belinda", "year": 1948, "genre": "drama", "difficulty": "hard"},
    {"en": "The Snake Pit", "year": 1948, "genre": "drama", "difficulty": "hard"},
    {"en": "The Treasure of the Sierra Madre", "year": 1948, "genre": "adventure", "difficulty": "hard", "ru": "Сокровища Сьерра-Мадре"},
    {"en": "The Bicycle Thief", "year": 1948, "genre": "drama", "difficulty": "medium", "ru": "Похититель велосипедов"},
    {"en": "The Third Man", "year": 1949, "genre": "noir", "difficulty": "medium", "ru": "Третий человек"},
    {"en": "The Bad and the Beautiful", "year": 1949, "genre": "drama", "difficulty": "hard"},
    {"en": "All the King's Men", "year": 1949, "genre": "drama", "difficulty": "hard"},
    {"en": "Adam's Rib", "year": 1949, "genre": "comedy", "difficulty": "medium"},
    {"en": "The Heiress", "year": 1949, "genre": "drama", "difficulty": "hard", "ru": "Наследница"},
    {"en": "She Shoulda Said No!", "year": 1949, "genre": "crime", "difficulty": "hard"},
    # --- 1950s ---------------------------------------------------------
    {"en": "The Thing from Another World", "year": 1951, "genre": "sci-fi", "difficulty": "easy", "ru": "Нечто с другого света"},
    {"en": "The Day the Earth Stood Still", "year": 1951, "genre": "sci-fi", "difficulty": "easy", "ru": "День, когда земля остановилась"},
    {"en": "The African Queen", "year": 1951, "genre": "adventure", "difficulty": "medium", "ru": "Африканская королева"},
    {"en": "The Red Badge of Courage", "year": 1951, "genre": "war", "difficulty": "hard", "ru": "Красный знак доблести"},
    {"en": "Detective Story", "year": 1951, "genre": "noir", "difficulty": "hard"},
    {"en": "The Snows of Kilimanjaro", "year": 1952, "genre": "drama", "difficulty": "hard"},
    {"en": "Limelight", "year": 1952, "genre": "comedy", "difficulty": "hard"},
    {"en": "High Noon", "year": 1952, "genre": "western", "difficulty": "easy", "ru": "Полдень"},
    {"en": "The Quiet Man", "year": 1953, "genre": "comedy", "difficulty": "medium", "ru": "Тихий человек"},
    {"en": "Shane", "year": 1953, "genre": "western", "difficulty": "easy", "ru": "Шейн"},
    {"en": "The War of the Worlds", "year": 1953, "genre": "sci-fi", "difficulty": "easy", "ru": "Война миров"},
    {"en": "Pick Up on South Street", "year": 1953, "genre": "noir", "difficulty": "hard"},
    {"en": "The Street with No Name", "year": 1948, "genre": "noir", "difficulty": "hard"},
    {"en": "The Big Combo", "year": 1955, "genre": "noir", "difficulty": "hard"},
    {"en": "The Phenix City Story", "year": 1955, "genre": "crime", "difficulty": "hard"},
    {"en": "The Killing", "year": 1956, "genre": "noir", "difficulty": "medium"},
    {"en": "Invasion of the Body Snatchers", "year": 1956, "genre": "sci-fi", "difficulty": "medium", "ru": "Вторжение похитителей тел"},
    {"en": "The Mole People", "year": 1956, "genre": "monster", "difficulty": "hard", "ru": "Люди-кроты"},
    {"en": "Earth vs. the Flying Saucers", "year": 1956, "genre": "sci-fi", "difficulty": "medium", "ru": "Земля против летающих тарелок"},
    {"en": "It Conquered the World", "year": 1956, "genre": "sci-fi", "difficulty": "hard"},
    {"en": "The Giant Claw", "year": 1957, "genre": "monster", "difficulty": "hard", "ru": "Гигантская клешня"},
    {"en": "The Monster That Challenged the World", "year": 1957, "genre": "monster", "difficulty": "hard"},
    {"en": "Not of This Earth", "year": 1957, "genre": "sci-fi", "difficulty": "hard"},
    {"en": "Reformatory Girls", "year": 1957, "genre": "crime", "difficulty": "hard"},
    {"en": "Girls in Prison", "year": 1956, "genre": "crime", "difficulty": "hard"},
    {"en": "Reform School Girls", "year": 1957, "genre": "crime", "difficulty": "hard"},
    {"en": "The Fly", "year": 1958, "genre": "sci-fi", "difficulty": "medium", "ru": "Муха"},
    {"en": "I Married a Monster from Outer Space", "year": 1958, "genre": "sci-fi", "difficulty": "hard"},
    {"en": "The Blob", "year": 1958, "genre": "sci-fi", "difficulty": "medium"},
    {"en": "Attack of the 50 Foot Woman", "year": 1958, "genre": "sci-fi", "difficulty": "medium"},
    {"en": "It! The Terror from Beyond Space", "year": 1958, "genre": "sci-fi", "difficulty": "hard"},
    {"en": "Attack of the Puppet People", "year": 1958, "genre": "sci-fi", "difficulty": "hard"},
    {"en": "House on Haunted Hill", "year": 1959, "genre": "horror", "difficulty": "medium", "ru": "Дом на холме с призраками"},
    {"en": "Plan 9 from Outer Space", "year": 1959, "genre": "sci-fi", "difficulty": "easy", "ru": "План 9 из космоса"},
    {"en": "The Giant Gila Monster", "year": 1959, "genre": "monster", "difficulty": "hard"},
    {"en": "Glen or Glenda", "year": 1959, "genre": "horror", "difficulty": "hard", "ru": "Глен или Гленда"},
    # --- 1960s ---------------------------------------------------------
    {"en": "The Leech Woman", "year": 1960, "genre": "horror", "difficulty": "hard", "ru": "Женщина-пиявка"},
    {"en": "The Atom Age Vampire", "year": 1960, "genre": "horror", "difficulty": "hard"},
    {"en": "The Atomic Submarine", "year": 1960, "genre": "sci-fi", "difficulty": "hard"},
    {"en": "The Little Shop of Horrors", "year": 1960, "genre": "comedy", "difficulty": "medium", "ru": "Маленький магазинчик ужасов"},
    {"en": "Tormented", "year": 1960, "genre": "horror", "difficulty": "hard"},
    {"en": "The Brain That Wouldn't Die", "year": 1962, "genre": "horror", "difficulty": "hard", "ru": "Мозг, который не хотел умирать"},
    {"en": "Carnival of Souls", "year": 1962, "genre": "horror", "difficulty": "medium", "ru": "Карнавал душ"},
    {"en": "The Crawling Hand", "year": 1963, "genre": "horror", "difficulty": "hard"},
    {"en": "Blood Feast", "year": 1963, "genre": "horror", "difficulty": "hard", "ru": "Кровавый пир"},
    {"en": "Santa Claus Conquers the Martians", "year": 1964, "genre": "sci-fi", "difficulty": "easy", "ru": "Санта-Клаус побеждает марсиан"},
    {"en": "Devil Doll", "year": 1964, "genre": "horror", "difficulty": "hard", "ru": "Чертова кукла"},
    {"en": "The Last Man on Earth", "year": 1964, "genre": "horror", "difficulty": "hard", "ru": "Последний человек на Земле"},
    {"en": "Too Many Mothers", "year": 1961, "genre": "comedy", "difficulty": "hard"},
    {"en": "Manos: The Hands of Fate", "year": 1966, "genre": "horror", "difficulty": "medium", "ru": "Манос: Руки судьбы"},
    {"en": "Night of the Living Dead", "year": 1968, "genre": "horror", "difficulty": "easy", "ru": "Ночь живых мертвецов"},
    # --- 1970s+ selected public-domain titles -------------------------
    {"en": "Horror of the Blood Monsters", "year": 1970, "genre": "horror", "difficulty": "hard"},
    {"en": "The Legend of Boggy Creek", "year": 1972, "genre": "horror", "difficulty": "hard", "ru": "Легенда о Боги-Крик"},
    {"en": "Moon Men Return", "year": 1975, "genre": "sci-fi", "difficulty": "hard"},
    {"en": "I Spit on Your Grave", "year": 1978, "genre": "crime", "difficulty": "hard", "ru": "Я плюю на твою могилу"},
    {"en": "The Mutilator", "year": 1983, "genre": "horror", "difficulty": "hard"},
    {"en": "King Chicken", "year": 1986, "genre": "horror", "difficulty": "hard"},
    # --- second-pass candidates: mostly pre-1931 / expired-copyright ----
    {"en": "Battleship Potemkin", "year": 1925, "genre": "war", "difficulty": "medium", "ru": "Броненосец Потёмкин"},
    {"en": "Mother", "year": 1926, "genre": "drama", "difficulty": "medium", "ru": "Мать"},
    {"en": "Earth", "year": 1930, "genre": "drama", "difficulty": "hard", "ru": "Земля"},
    {"en": "October", "year": 1928, "genre": "war", "difficulty": "hard", "ru": "Октябрь"},
    {"en": "The End of St. Petersburg", "year": 1927, "genre": "drama", "difficulty": "hard"},
    {"en": "Storm over Asia", "year": 1928, "genre": "adventure", "difficulty": "hard"},
    {"en": "The Freshman", "year": 1925, "genre": "comedy", "difficulty": "medium"},
    {"en": "Safety Last!", "year": 1923, "genre": "comedy", "difficulty": "medium", "ru": "Безопасность прежде всего!"},
    {"en": "Sherlock Jr.", "year": 1924, "genre": "comedy", "difficulty": "medium"},
    {"en": "The Cameraman", "year": 1928, "genre": "comedy", "difficulty": "hard"},
    {"en": "Steamboat Bill, Jr.", "year": 1928, "genre": "comedy", "difficulty": "medium", "ru": "Пароход Билл"},
    {"en": "The Circus", "year": 1928, "genre": "comedy", "difficulty": "medium"},
    {"en": "Our Hospitality", "year": 1923, "genre": "comedy", "difficulty": "medium"},
    {"en": "City Lights", "year": 1931, "genre": "comedy", "difficulty": "medium", "ru": "Городские огни"},
    {"en": "Dr. Jekyll and Mr. Hyde", "year": 1920, "genre": "horror", "difficulty": "medium", "ru": "Доктор Джекилл и мистер Хайд"},
    {"en": "The Last of the Mohicans", "year": 1920, "genre": "adventure", "difficulty": "hard"},
    {"en": "The Son of the Sheik", "year": 1926, "genre": "adventure", "difficulty": "hard"},
    {"en": "Sunrise: A Song of Two Humans", "year": 1927, "genre": "drama", "difficulty": "hard", "ru": "Восход"},
    {"en": "The Last Laugh", "year": 1924, "genre": "drama", "difficulty": "hard"},
    {"en": "The Passion of Joan of Arc", "year": 1928, "genre": "drama", "difficulty": "medium", "ru": "Страсти Жанны д'Арк"},
    {"en": "The Fall of the House of Usher", "year": 1928, "genre": "horror", "difficulty": "hard", "ru": "Падение дома Ашеров"},
    {"en": "The Hands of Orlac", "year": 1924, "genre": "horror", "difficulty": "hard"},
    {"en": "Waxworks", "year": 1924, "genre": "horror", "difficulty": "hard"},
    {"en": "The Extraordinary Adventures of Mr. West", "year": 1924, "genre": "comedy", "difficulty": "hard"},
    {"en": "The Oyster Princess", "year": 1919, "genre": "comedy", "difficulty": "hard"},
    {"en": "Cabiria", "year": 1914, "genre": "epic", "difficulty": "hard"},
    {"en": "Quo Vadis", "year": 1913, "genre": "epic", "difficulty": "hard"},
    {"en": "Intolerance", "year": 1916, "genre": "drama", "difficulty": "hard"},
    {"en": "Salomé", "year": 1923, "genre": "drama", "difficulty": "hard"},
    {"en": "The Iron Horse", "year": 1924, "genre": "western", "difficulty": "hard"},
    {"en": "3 Bad Men", "year": 1926, "genre": "western", "difficulty": "hard"},
    {"en": "The Virginian", "year": 1923, "genre": "western", "difficulty": "medium", "ru": "Виргинец"},
    {"en": "The Blue Angel", "year": 1930, "genre": "drama", "difficulty": "medium", "ru": "Голубой ангел"},
    {"en": "M", "year": 1931, "genre": "thriller", "difficulty": "medium", "ru": "М"},
    {"en": "The Testament of Dr. Mabuse", "year": 1933, "genre": "thriller", "difficulty": "hard"},
    {"en": "The Invisible Man", "year": 1933, "genre": "horror", "difficulty": "easy", "ru": "Невидимка"},
    {"en": "King Kong", "year": 1933, "genre": "adventure", "difficulty": "easy", "ru": "Кинг-Конг"},
    {"en": "The Old Dark House", "year": 1932, "genre": "horror", "difficulty": "medium"},
    {"en": "The Vampire Bat", "year": 1933, "genre": "horror", "difficulty": "hard"},
    {"en": "The Ghoul", "year": 1933, "genre": "horror", "difficulty": "hard"},
    {"en": "The Gorilla", "year": 1939, "genre": "comedy", "difficulty": "medium"},
    {"en": "The Cat and the Canary", "year": 1939, "genre": "comedy", "difficulty": "medium", "ru": "Кошка и канарейка"},
    {"en": "The Spiral Staircase", "year": 1946, "genre": "thriller", "difficulty": "hard"},
    {"en": "Gilda", "year": 1946, "genre": "noir", "difficulty": "medium", "ru": "Гильда"},
    {"en": "Notorious", "year": 1946, "genre": "thriller", "difficulty": "medium"},
    {"en": "The Big Sleep", "year": 1946, "genre": "noir", "difficulty": "medium", "ru": "Большой сон"},
    {"en": "The Picture of Dorian Gray", "year": 1945, "genre": "horror", "difficulty": "medium", "ru": "Портрет Дориана Грея"},
    {"en": "The Seventh Victim", "year": 1943, "genre": "horror", "difficulty": "hard"},
    {"en": "I Walked with a Zombie", "year": 1943, "genre": "horror", "difficulty": "medium"},
    {"en": "The Ghost Ship", "year": 1943, "genre": "horror", "difficulty": "hard"},
    {"en": "The Leopard Man", "year": 1943, "genre": "horror", "difficulty": "hard"},
    {"en": "The Invisible Man's Revenge", "year": 1944, "genre": "horror", "difficulty": "medium"},
    {"en": "The Woman in Green", "year": 1945, "genre": "horror", "difficulty": "hard"},
    {"en": "The Cat People", "year": 1942, "genre": "horror", "difficulty": "medium", "ru": "Люди-кошки"},
    {"en": "The Gorilla Men", "year": 1945, "genre": "horror", "difficulty": "hard"},
    {"en": "The Brute Man", "year": 1946, "genre": "horror", "difficulty": "hard"},
    {"en": "The Creeping Unknown", "year": 1956, "genre": "horror", "difficulty": "hard"},
    # --- third-pass candidates: more silent/early features -------------
    {"en": "Broken Blossoms", "year": 1919, "genre": "drama", "difficulty": "hard"},
    {"en": "The Toll of the Sea", "year": 1922, "genre": "romance", "difficulty": "hard"},
    {"en": "La Roue", "year": 1923, "genre": "drama", "difficulty": "hard"},
    {"en": "The Man Who Laughs", "year": 1928, "genre": "drama", "difficulty": "medium", "ru": "Человек, который смеётся"},
    {"en": "The Beloved Rogue", "year": 1927, "genre": "adventure", "difficulty": "medium"},
    {"en": "The Winning of Barbara Worth", "year": 1926, "genre": "drama", "difficulty": "hard"},
    {"en": "The Torrent", "year": 1926, "genre": "drama", "difficulty": "hard"},
    {"en": "The Sea Hawk", "year": 1924, "genre": "adventure", "difficulty": "hard"},
    {"en": "The King of Kings", "year": 1927, "genre": "epic", "difficulty": "hard", "ru": "Царь царей"},
    {"en": "The Big Trail", "year": 1930, "genre": "western", "difficulty": "medium"},
    {"en": "The Dark Horse", "year": 1932, "genre": "comedy", "difficulty": "medium"},
    {"en": "The Cat Creeps", "year": 1930, "genre": "horror", "difficulty": "hard"},
    {"en": "The Monster", "year": 1925, "genre": "horror", "difficulty": "hard"},
    {"en": "The Bat", "year": 1926, "genre": "horror", "difficulty": "hard"},
    {"en": "The Phantom", "year": 1922, "genre": "horror", "difficulty": "medium"},
    {"en": "The Vanishing American", "year": 1925, "genre": "western", "difficulty": "hard"},
    {"en": "The Pagan", "year": 1921, "genre": "drama", "difficulty": "hard"},
    {"en": "The Cheat", "year": 1922, "genre": "drama", "difficulty": "hard"},
    {"en": "The Student Prince", "year": 1927, "genre": "musical", "difficulty": "hard"},
    {"en": "The Merry Widow", "year": 1925, "genre": "musical", "difficulty": "hard"},
    {"en": "The Wedding March", "year": 1928, "genre": "comedy", "difficulty": "hard"},
    {"en": "Sumurun", "year": 1920, "genre": "drama", "difficulty": "hard"},
    {"en": "Tol'able David", "year": 1921, "genre": "drama", "difficulty": "hard"},
    {"en": "The Sky Rider", "year": 1928, "genre": "western", "difficulty": "hard"},
    {"en": "The Sky Pilot", "year": 1921, "genre": "adventure", "difficulty": "hard"},
    {"en": "The Sky Parade", "year": 1930, "genre": "comedy", "difficulty": "hard"},
    {"en": "The Sky King", "year": 1930, "genre": "adventure", "difficulty": "hard"},
]


def norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9а-яё]+", " ", (s or "").casefold())).strip()


_CAT_OK_DROP = {
    "category", "film", "films", "movie", "movies", "picture",
    "pictures", "silent", "sound", "remake", "version", "serial",
    "serials", "american", "british", "french", "german", "italian",
    "soviet", "swedish", "norwegian", "danish", "indian", "japanese",
    "chinese", "mexican", "australian", "canadian", "united", "states",
    "kingdom",
}
_YEAR_RE = re.compile(r"(?:18|19|20)\d{2}")


def category_title_ok(cand: dict, cat: str) -> bool:
    """Category must be *this* film, not a longer title containing it.

    After dropping film/country/format qualifiers and years, the
    remaining words must equal the candidate title exactly — this
    rejects e.g. ``Vivien Leigh in Gone with the Wind`` for ``The Wind``.
    A contradictory year in the category title is also rejected.
    """
    title = norm_text(cand["en"])
    ct = norm_text(cat)
    if ct.startswith("category "):
        ct = ct[len("category "):]
    if not title or not ct:
        return False
    years = set(_YEAR_RE.findall(ct))
    if years and str(int(cand["year"])) not in years:
        return False
    words = [w for w in ct.split()
             if w not in _CAT_OK_DROP and not _YEAR_RE.fullmatch(w)]
    return " ".join(words) == title


def strip_html(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    return html.unescape(re.sub(r"\s+", " ", s)).strip()


class Commons:
    def __init__(self) -> None:
        self.s = requests.Session()
        self.s.headers.update(UA)

    def api(self, params: dict, retries: int = 5) -> dict:
        params = dict(params)
        params.update({"action": "query", "format": "json"})
        for attempt in range(retries):
            try:
                r = self.s.get(API, params=params, timeout=30)
                if r.status_code == 429 or r.status_code >= 500:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                r.raise_for_status()
                return r.json()
            except Exception:
                if attempt == retries - 1:
                    raise
                time.sleep(1.0 * (attempt + 1))
        return {}

    def search_categories(self, cand: dict) -> list[str]:
        title, year = cand["en"], int(cand["year"])
        queries = [
            f'"{title}" ({year} film)',
            f'"{title}" {year} film',
            f'"{title}" film',
            f'"{title}" {year}',
            f'"{title}"',
        ]
        out: list[tuple[int, str]] = []
        words = set(norm_text(title).split())
        for q in queries:
            try:
                data = self.api({"list": "search", "srsearch": q,
                                 "srnamespace": "14", "srlimit": "20"})
            except Exception:
                continue
            for item in data.get("query", {}).get("search", []):
                cat = item.get("title", "")
                if not cat.startswith("Category:"):
                    continue
                score = 0
                cn = norm_text(cat)
                if cat in {f"Category:{title}", f"Category:{title} ({year} film)",
                           f"Category:{title} ({year} American film)",
                           f"Category:{title} ({year} British film)"}:
                    score += 120
                elif title.casefold() in cat.casefold():
                    score += 50
                if str(year) in cat:
                    score += 35
                if "film" in cn or "movie" in cn:
                    score += 15
                if words and words <= set(cn.split()):
                    score += 20
                if re.search(r"series|franchise|photo|screening|event|festival|theater|cinema|"
                             r"poster|lobby|trailer|soundtrack|making|filming|actor|actress|"
                             r"premiere|release|award|book|novel|comics|tv", cn):
                    score -= 70
                if score > 0:
                    out.append((score, cat))
            time.sleep(0.8)
        best: dict[str, int] = {}
        for score, cat in out:
            best[cat] = max(best.get(cat, 0), score)
        return [c for c, _ in sorted(best.items(), key=lambda kv: kv[1], reverse=True)[:4]]

    def direct_categories(self, cand: dict) -> list[str]:
        """Most Commons film categories use '<Title> (<year> film)'.

        Trying exact category titles first avoids the category-search API
        for the common case and keeps requests spaced by categorymembers.
        """
        title, year = cand["en"], int(cand["year"])
        variants = [
            f"Category:{title} ({year} film)",
            f"Category:{title} ({year} American film)",
            f"Category:{title} ({year} British film)",
            f"Category:{title} ({year} French film)",
            f"Category:{title} ({year} Italian film)",
            f"Category:{title} ({year} German film)",
            f"Category:{title} ({year} Soviet film)",
            f"Category:{title} (film)",
            f"Category:{title} (movie)",
            f"Category:{title}",
        ]
        # Preserve order but drop accidental duplicates.
        return list(dict.fromkeys(variants))

    def existing_categories(self, cats: list[str]) -> list[str]:
        """Filter category titles to those that actually exist.

        One batched ``prop=categoryinfo`` request covers all direct
        title guesses, so a film costs ~1 discovery call instead of
        up to 10 ``categorymembers`` calls (important under 429s).
        """
        counts: dict[str, int] = {}
        for i in range(0, len(cats), 40):
            batch = cats[i:i + 40]
            try:
                data = self.api({"titles": "|".join(batch),
                                 "prop": "categoryinfo"})
            except Exception:
                continue
            for p in data.get("query", {}).get("pages", {}).values():
                title = p.get("title")
                if not title or "missing" in p:
                    continue
                info = p.get("categoryinfo") or {}
                counts[str(title)] = int(info.get("files") or 0)
            time.sleep(0.8)
        # Preserve the caller's priority order and skip empty shells
        # (e.g. "Category:Title (film)" disambiguation pages).
        return [c for c in cats if counts.get(c, 0) > 0]

    def category_files(self, cat: str) -> list[str]:
        cont, out = {}, []
        while True:
            params = {"list": "categorymembers", "cmtitle": cat,
                      "cmtype": "file", "cmlimit": "500", **cont}
            data = self.api(params)
            out += [m["title"] for m in data.get("query", {}).get("categorymembers", [])]
            if "continue" not in data:
                return out
            cont = data["continue"]
            time.sleep(0.8)

    def imageinfo(self, titles: list[str]) -> dict[str, dict]:
        result: dict[str, dict] = {}
        for i in range(0, len(titles), 40):
            batch = titles[i:i + 40]
            data = self.api({"titles": "|".join(batch), "prop": "imageinfo",
                             "iiprop": "url|size|mime|extmetadata",
                             "iiurlwidth": "960"})
            for p in data.get("query", {}).get("pages", {}).values():
                title = p.get("title")
                ii = (p.get("imageinfo") or [None])[0]
                if title and ii:
                    result[title] = ii
            time.sleep(0.8)
        return result


def license_ok(*vals: str) -> bool:
    text = " | ".join(v for v in vals if v)
    if BAD_LICENSE.search(text):
        return False
    return bool(GOOD_LICENSE.search(text))


def candidate_stills(c: Commons, cand: dict) -> tuple[str, list[dict]] | None:
    def scan(cats: list[str]) -> tuple[str, list[dict]] | None:
        for cat in cats:
            if not category_title_ok(cand, cat):
                continue
            try:
                members = c.category_files(cat)
            except Exception:
                continue
            files = []
            for f in members:
                if not f.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                    continue
                if BAD_NAME.search(f):
                    continue
                files.append(f)
            if not files:
                continue
            infos = c.imageinfo(files)
            good, maybe = [], []
            for f, ii in infos.items():
                em = ii.get("extmetadata") or {}
                desc = strip_html(str((em.get("ImageDescription") or {}).get("value") or ""))
                lic = " | ".join(str((em.get(k) or {}).get("value") or "") for k in (
                    "LicenseShortName", "UsageTerms", "License"))
                artist = strip_html(str((em.get("Artist") or {}).get("value") or ""))
                credit = strip_html(str((em.get("Credit") or {}).get("value") or ""))
                cats_meta = str((em.get("Categories") or {}).get("value") or "")
                # If the file/category text names a different year, it is
                # probably a remake/other film — fail closed.
                year_blob = f + " " + desc
                if _YEAR_RE.search(year_blob):
                    years = set(_YEAR_RE.findall(year_blob))
                    if str(int(cand["year"])) not in years:
                        continue
                if not license_ok(lic):
                    continue
                if BAD_DESC.search(f) or BAD_DESC.search(desc):
                    continue
                # Require a real scene/still signal. A bare number is not enough:
                # it also matches premiere dates, marquees and cinema photos.
                # Files that only pass the weaker checks are kept as a
                # fallback pool — category membership + title match still
                # make them plausible film images.
                strict = bool(GOOD_NAME_STRICT.search(f)
                              or GOOD_DESC_STRICT.search(desc))
                if not strict:
                    numeric_name = bool(re.search(r"\d", Path(urllib.parse.unquote(f)).stem))
                    film_context = bool(re.search(r"\b(film|movie|scene|still|frame|screenshot)\b", desc, re.I))
                    strict = bool(numeric_name and film_context)
                if int(ii.get("width") or 0) < 320 or int(ii.get("height") or 0) < 200:
                    continue
                if int(ii.get("size") or 0) > 15_000_000:
                    continue
                # The still should plausibly belong to this film/category.
                blob = f + " " + desc + " " + cats_meta
                if norm_text(cand["en"]) not in norm_text(blob) and cand["en"].casefold() not in blob.casefold():
                    # Some numeric files only say "Scene from the movie"; category membership is enough then.
                    if not GOOD_DESC.search(desc):
                        continue
                rec = {"file_title": f, "info": ii, "desc": desc,
                       "license": str((em.get("LicenseShortName") or {}).get("value") or lic),
                       "license_url": str((em.get("LicenseUrl") or {}).get("value") or ""),
                       "artist": artist, "credit": credit, "category": cat,
                       "_pool": "strict" if strict else "maybe"}
                (good if strict else maybe).append(rec)
            pool = good or maybe
            if pool:
                return cat, pool
        return None

    direct = c.existing_categories(c.direct_categories(cand))
    found = scan(direct)
    if found:
        return found
    return scan(c.search_categories(cand))


def frame_score(item: dict) -> tuple[int, int]:
    name = item["file_title"]
    m = re.search(r"(\d{1,3})\s*(?:\.5)?\s*$", Path(urllib.parse.unquote(name)).stem)
    # Prefer mid/late numbered stills over opening/title-like first frames.
    num = int(m.group(1)) if m else 50
    score = 0
    if GOOD_DESC.search(item.get("desc") or ""):
        score += 3
    if re.search(r"screenshot|cropped", name, re.I):
        score += 1
    if 2 <= num <= 18:
        score += 2
    elif num > 18:
        score += 1
    return (score, -abs(num - 8))


def choose_stills(items: list[dict], per_film: int) -> list[dict]:
    items = sorted(items, key=frame_score, reverse=True)
    # De-duplicate by description similarity is unnecessary; Commons file titles are unique.
    return items[:per_film]


def process_image(url: str) -> tuple[bytes, int, int]:
    from PIL import Image, ImageOps
    data = None
    for attempt in range(5):
        try:
            r = requests.get(url, headers=UA, timeout=60)
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(1.5 * (attempt + 1))
                continue
            r.raise_for_status()
            data = r.content
            break
        except requests.RequestException:
            if attempt == 4:
                raise
            time.sleep(1.0 * (attempt + 1))
    if data is None:
        raise RuntimeError("image download failed")
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", im.size, (255, 255, 255))
        if im.mode == "P":
            im = im.convert("RGBA")
        bg.paste(im, mask=im.split()[-1] if im.mode in ("RGBA", "LA") else None)
        im = bg
    else:
        im = im.convert("RGB")
    im.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=86, optimize=True, exif=b"")
    data = out.getvalue()
    return data, im.width, im.height


def thumb_url(item: dict, width: int = 960) -> str:
    """thumb.wikimedia.org URL — upload.wikimedia.org is 429-prone.

    imageinfo ``url`` already contains the /wikipedia/commons/<h1>/<h2>/
    path; rewrite it to the /thumb/ endpoint on the thumb host. Falls
    back to an MD5-derived path from the file title.
    """
    info = item.get("info") or {}
    url = str(info.get("url") or "")
    if url:
        path = urllib.parse.urlparse(url).path
        seg = [s for s in path.split("/") if s]
        if len(seg) >= 5:
            enc = seg[-1]
            try:
                fn = urllib.parse.unquote(enc)
                thumb_name = urllib.parse.quote(fn, safe="()")
                return ("https://thumb.wikimedia.org/wikipedia/commons/"
                        f"thumb/{seg[-3]}/{seg[-2]}/{enc}/"
                        f"{width}px-{thumb_name}")
            except Exception:
                pass
    title = str(item.get("file_title") or "").removeprefix("File:")
    fn = title.replace(" ", "_")
    enc = urllib.parse.quote(fn, safe="()")
    h = hashlib.md5(fn.encode("utf-8")).hexdigest()
    return ("https://thumb.wikimedia.org/wikipedia/commons/thumb/"
            f"{h[0]}/{h[:2]}/{enc}/{width}px-{enc}")


def stable_hash(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def build_entry(cand: dict, film_key: str, idx: int, item: dict, blob: bytes, width: int, height: int, out_dir: Path) -> dict:
    sha = hashlib.sha256(blob).hexdigest()
    asset_id = "mf_" + stable_hash(film_key, str(idx), sha)[:16]
    rel = f"{asset_id}.jpg"
    path = out_dir / rel
    path.write_bytes(blob)
    title_en = cand["en"]
    answer = cand.get("ru") or title_en
    accepted = []
    for a in [answer, title_en, cand.get("ru"), *cand.get("aliases", [])]:
        if a and normalize(a) not in {normalize(x) for x in accepted}:
            accepted.append(a)
    if normalize(title_en) not in {normalize(x) for x in accepted}:
        accepted.insert(1 if answer != title_en else 0, title_en)
    genre = cand["genre"]
    year = int(cand["year"])
    prompt = f"Кадр из фильма {year} года. Жанр: {GENRE_LABELS[genre]}. Назовите фильм."
    eid = "mf_" + stable_hash(film_key, rel, sha)[:16]
    desc = item.get("desc") or ""
    credit = item.get("credit") or ""
    artist = item.get("artist") or ""
    generic = {"", "screenshot", "own work", "unknown", "unknown author",
               "transferred from en.wikipedia to commons", "photographer unknown"}
    attribution = "Wikimedia Commons contributor"
    if credit and credit.casefold() not in generic and not credit.startswith("http"):
        attribution = credit
    elif artist and artist.casefold() not in generic and " " not in artist.strip():
        attribution = artist
    attribution = re.sub(r"\s+", " ", attribution).strip()[:300] or "Wikimedia Commons contributor"
    file_title = item["file_title"]
    source_url = "https://commons.wikimedia.org/wiki/" + urllib.parse.quote(file_title.replace(" ", "_"), safe="():,_")
    return {
        "id": eid,
        "film_key": film_key,
        "answer": answer,
        "accepted": accepted,
        "prompt": prompt,
        "original_title": title_en,
        "year": year,
        "genre": genre,
        "category": GENRE_LABELS[genre],
        "difficulty": cand.get("difficulty") or "medium",
        "enabled": True,
        "explanation": f"{answer} ({year}), {GENRE_LABELS[genre]}. Кадр: Wikimedia Commons ({desc[:120] or file_title}).",
        "asset": {
            "asset_id": asset_id,
            "file": rel,
            "mime": "image/jpeg",
            "width": width,
            "height": height,
            "bytes": len(blob),
            "sha256": sha,
            "license": item.get("license") or "Public domain",
            "license_url": item.get("license_url") or "",
            "source_url": source_url,
            "attribution": attribution,
            "commons_file": file_title,
            "commons_category": item.get("category") or "",
            "pool": item.get("_pool") or "strict",
        },
    }


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="max films to process (0=all)")
    ap.add_argument("--per-film", type=int, default=2)
    ap.add_argument("--only", default="", help="comma-separated candidate titles")
    ap.add_argument("--resume", action="store_true",
                    help="keep entries/report from a previous partial run")
    ap.add_argument("--retry-skipped", action="store_true",
                    help="with --resume: reprocess titles that produced no tasks")
    ap.add_argument("--out-catalog", default=str(CATALOG_PATH))
    ap.add_argument("--asset-dir", default=str(ASSET_ROOT))
    ap.add_argument("--report", default=str(ROOT / "tools" / "movie_frame_build_report.json"))
    ap.add_argument("--workers", type=int, default=1,
                    help="parallel film workers (each keeps its own Commons session)")
    args = ap.parse_args()

    cands = list(CANDIDATES)
    if args.only:
        wanted = {x.strip().casefold() for x in args.only.split(",") if x.strip()}
        cands = [c for c in cands if c["en"].casefold() in wanted]
    if args.limit:
        cands = cands[:args.limit]

    out_dir = Path(args.asset_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_catalog = Path(args.out_catalog)
    report_path = Path(args.report)
    entries: list[dict] = []
    report: dict = {"selected": [], "skipped": [], "processed": [],
                    "entries": 0, "films": 0}
    if args.resume:
        if out_catalog.is_file():
            try:
                prev = json.loads(out_catalog.read_text(encoding="utf-8"))
                entries = [e for e in (prev.get("entries") or [])
                           if isinstance(e, dict)]
            except Exception:
                entries = []
        if report_path.is_file():
            try:
                prev_report = json.loads(report_path.read_text(encoding="utf-8"))
                report["selected"] = prev_report.get("selected") or []
                report["skipped"] = prev_report.get("skipped") or []
                report["processed"] = prev_report.get("processed") or []
            except Exception:
                pass
        done = {str(t) for t in report.get("processed") or []}
        if args.retry_skipped:
            ok = {str(s.get("title")) for s in report.get("selected") or []
                  if isinstance(s, dict)}
            retry = {str(s.get("title")) for s in report.get("skipped") or []
                     if isinstance(s, dict)} - ok
            cands = [c for c in cands if c["en"] in retry]
        else:
            cands = [c for c in cands if c["en"] not in done]
    # Oldest-first: silent/early features have the best Commons coverage.
    cands.sort(key=lambda c: int(c.get("year") or 9999))

    def flush() -> None:
        catalog = {
            "schema_version": 1,
            "content_version": "0.1.0",
            "game": "movie_frame",
            "locale": "ru",
            "source_note": "Film stills sourced from Wikimedia Commons categories; each asset keeps Commons file/category, license and attribution. Catalog is generated by tools/build_movie_frame_catalog.py.",
            "entries": entries,
        }
        out_catalog.parent.mkdir(parents=True, exist_ok=True)
        out_catalog.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
        report["entries"] = len(entries)
        report["films"] = len({e.get("film_key") for e in entries})
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")

    _tls = threading.local()

    def worker_commons() -> Commons:
        c = getattr(_tls, "commons", None)
        if c is None:
            c = Commons()
            _tls.commons = c
        return c

    def process_one(cand: dict) -> dict:
        """Network+image work for one film; returns entries/skip info."""
        title = cand["en"]
        commons = worker_commons()
        try:
            found = candidate_stills(commons, cand)
        except Exception as exc:
            return {"title": title, "entries": [],
                    "skipped": [{"title": title, "reason": f"api error: {exc}"}]}
        if not found:
            return {"title": title, "entries": [],
                    "skipped": [{"title": title, "reason": "no licensed stills"}]}
        cat, items = found
        chosen = choose_stills(items, args.per_film)
        if not chosen:
            return {"title": title, "entries": [],
                    "skipped": [{"title": title, "reason": "no selectable stills"}]}
        film_key = "film_" + stable_hash(normalize(cand["en"]), str(cand["year"]))[:16]
        made = []
        item_skips = []
        for idx, item in enumerate(chosen, 1):
            try:
                # thumb.wikimedia.org serves generated thumbs and is not
                # the 429-prone upload.wikimedia.org path.
                url = thumb_url(item, width=960)
                blob, w, h = process_image(url)
            except Exception as exc:
                item_skips.append({"title": title,
                                   "reason": f"download/process failed: {exc}"})
                continue
            if len(blob) > 2_500_000 or min(w, h) < 240:
                continue
            made.append(build_entry(cand, film_key, idx, item, blob, w, h, out_dir))
            time.sleep(0.8)
        out = {"title": title, "entries": made, "skipped": item_skips,
               "category": cat if made else None}
        time.sleep(0.8)
        return out

    total = len(cands)
    workers = max(1, int(args.workers or 1))
    if workers == 1:
        results = (process_one(c) for c in cands)
    else:
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
        results = pool.map(process_one, cands)
    try:
        for n, res in enumerate(results, 1):
            title = res["title"]
            made = res.get("entries") or []
            for sk in res.get("skipped") or []:
                report["skipped"].append(sk)
            if made:
                entries.extend(made)
                report["selected"].append({
                    "title": title,
                    "year": next((c["year"] for c in cands
                                  if c["en"] == title), None),
                    "category": res.get("category"),
                    "tasks": len(made),
                    "files": [m["asset"]["commons_file"] for m in made]})
                print(f"[{n}/{total}] {title}: {len(made)} task(s) "
                      f"from {res.get('category')}", flush=True)
            elif not res.get("skipped"):
                report["skipped"].append({"title": title,
                                          "reason": "image processing failed"})
                print(f"[{n}/{total}] {title}: image processing failed",
                      flush=True)
            elif res.get("skipped") and not any(
                    "download/process" in str(s.get("reason"))
                    for s in res["skipped"]):
                # Discovery-level skip already printed via reason below.
                pass
            for sk in res.get("skipped") or []:
                reason = str(sk.get("reason") or "")
                if "api error" in reason:
                    print(f"[{n}/{total}] {title}: API error {reason}",
                          flush=True)
                elif "no licensed stills" in reason \
                        or "no selectable stills" in reason:
                    print(f"[{n}/{total}] {title}: no stills", flush=True)
            report["processed"].append(title)
            flush()
    finally:
        if workers != 1:
            pool.shutdown(wait=True)

    flush()
    print(f"Wrote {len(entries)} tasks / {report['films']} films -> {out_catalog}")
    print(f"Skipped {len(report['skipped'])} candidates; report -> {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
