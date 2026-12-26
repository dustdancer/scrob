# Active filter chips

Every active filter is shown as a small chip above the results. The x on a chip removes that one filter; you do not have
to open the filter panel.

![Three active filters above the results](images/active-filter-chips.png)

## What it is good for

The original shows how many filters are active, but not which ones. To see or undo a single one you open the panel, find
the section and apply again. With the chips you see it at a glance and take it off with one click.

## How to use it

1. Open **Movies** or **Shows**, either Explore or My Collection.
2. Set some filters in the filter panel and apply them.
3. Each value appears as a chip, for example `Genre: Drama`. Excluded values read `Genre: not Horror`.
4. Click a chip to remove just that value. The other filters stay, and the list starts again at page 1.

A [range slider](range-sliders.md) is one chip for both ends, for example `Year: 1995 – 2020`; its x clears the whole range.

On a phone the chips wrap onto several lines:

<img src="images/active-filter-chips-phone.png" alt="Filter chips on a phone" width="300" />

## Limits

- Explore Movies/Shows, My Collection Movies/Shows and the [calendar](calendar-filters.md) only. Other pages do not have
  chips yet.
- Chips for excluded values appear only where the filter panel can exclude something (genre and language on Explore).
- Nothing to configure, and no change to the database.

## Status

Not part of the original Scrob yet; proposed there as [#666](https://github.com/ellite/scrob/pull/666).

Films in the pictures: [Blender Foundation, CC BY](picture-credits.md). Other details are made up.
