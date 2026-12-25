# Sorting without "The" and "A"

A-Z ignores a leading article and punctuation: "The Amber Coast" is found under A, not under T.

![My Movies sorted A-Z: The Amber Coast, Atlas of Small Rooms, A Borrowed Winter, 'Bout Midnight](images/sort-titles.png)

## What it is good for

In the original, every title starting with "The" ends up in one long block under T. If you use another metadata language,
the order there also follows the English title although the translated one is shown.

## How to use it

Nothing to do. It applies wherever titles are sorted A-Z: My Movies, My Shows, lists and the progress page.

## Limits

- Articles are known for English, German, French, Spanish, Italian, Dutch and Portuguese. Titles in other languages are
  sorted by their first word.
- The article rules follow your metadata language. A title that is the same in English is treated as English: "Das Boot" stays
  under D and "Les Misérables" under L.
- Accents do not count: "É" sorts like "E".
- **Changes the database:** a sort column is added to four tables and filled on the first start. With a large library that
  start takes longer. Back up the database first; see [About this fork](../../README.md#about-this-fork).

## Status

Not part of the original Scrob yet; proposed there as [#613](https://github.com/ellite/scrob/pull/613).
