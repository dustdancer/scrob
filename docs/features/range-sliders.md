# Range sliders in the filter panel

Year, rating, runtime and your own rating are sliders with two handles: pick a range instead of ticking single values.

![Year and runtime as sliders in the filter panel](images/range-sliders.png)

## What it is good for

"Something from the nineties, under two hours" takes two drags. The original has no runtime filter, lists every year as its
own checkbox, and its rating filter exists on Explore only and just knows a lower limit.

## How to use it

1. Open **Movies** or **Shows**, either Explore or My Collection, and open **Filters**.
2. Drag the handles under **Year**, **Rating**, **Runtime** (for shows **Episode runtime**) or **My Rating**.
3. Click **Apply Filters**.

A handle left at its end means "no limit" on that side. The highest runtime stop, `240+` for movies and `120+` for episodes,
means no upper limit as well. Each slider becomes one [filter chip](active-filter-chips.md); its x clears both ends.

<img src="images/range-sliders-phone.png" alt="The sliders on a phone" width="300" />

## Limits

- Titles without the value in question are left out while its slider is active: an unknown runtime is not "short".
- One exception: TMDB gives titles nobody has voted on a rating of 0. In My Collection they can therefore show up when only
  the upper end of **Rating** is set.
- For shows in My Collection the runtime is the average of the episodes Scrob knows.
- Old links and saved filters keep working. A saved filter with single years becomes the span from the first to the last.
- Nothing to configure, and no change to the database.

## Status

Not part of the original Scrob yet; proposed there as [#667](https://github.com/ellite/scrob/pull/667).

Films in the pictures: [Blender Foundation, CC BY](picture-credits.md). Other details are made up.
