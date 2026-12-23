# Carousel templates

Shown in the Template Store's **Carousel** tab, from app version 3.2.5. Older versions never read this
folder. Never put a carousel in `Templates/`: older versions would open it as one very wide picture
(the index script refuses it there).

## Add a template

1. Make the carousel in a debug build of the app and export it with the `{}` button. It writes:

   | File | What it is |
   |------|------------|
   | `Name.json` | the recipe |
   | `Name.jpg` | the cover: slide 1 plus half of slide 2 |
   | `Name_s1.jpg`, `Name_s2.jpg`, … | one image per slide |

2. Put all of them in a pack folder: `CarouselTemplates/Travel/`. The file name becomes the title.
3. Free template: rename only the recipe to `Name_F.json`. Without `_F` it is Pro. Free templates can have
   at most 10 slides.
4. Check it:

   ```bash
   python3 scripts/generate_carousel_index.py --check
   ```

5. Optional, for search: write the index, then tag the new covers.

   ```bash
   python3 scripts/generate_carousel_index.py
   ```

   ```bash
   python3 scripts/autotag_assets.py --kinds carousels
   ```

6. Push. CI writes `carousel_index.json` and publishes. New carousel packs send no notification, because
   people on older versions couldn't open them.

A template with a problem is left out, with the reason, and the others are still published. In GitHub
Actions the reason is on the run's page.

## Order

`store_order.json` works like the one in `Templates/`: `top`, `packs`, then `templates` inside a pack.
Everything not listed follows A–Z.

## See it in the Simulator before publishing

Write the index (step 5), serve this repository, then start the app with
`-debug.otaContentBaseOverride http://localhost:8791 -debug_carousel_enabled YES` and pull to refresh in the
Template Store.

```bash
python3 -m http.server 8791
```
