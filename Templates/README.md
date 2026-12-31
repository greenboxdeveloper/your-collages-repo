# Templates

One folder per event: `Templates/Christmas/`, `Templates/New Year/`… Regular templates and carousels go in the
same folder. The scripts tell them apart and write two lists:

| List | What's in it | Who reads it |
|------|--------------|--------------|
| `templates_index.json` | regular templates | every app version |
| `carousel_index.json` | carousels | app 3.2.5 and later |

Never edit these lists by hand. Before 3.2.5 the app can't show slides, so people on older versions see the
regular templates only.

In 3.2.5 and later, **Christmas** in the Template Store shows both kinds together, and **Carousel** shows the
carousels of every event. For carousels that belong to no event, use a folder named `Carousel`.

## Add a regular template

Put `Name.json` and `Name.jpg` in the event folder and push.

## Add a carousel

1. Make the carousel in a debug build of the app and export it with the `{}` button. It writes:

   | File | What it is |
   |------|------------|
   | `Name.json` | the recipe |
   | `Name.jpg` | the cover: slide 1 plus half of slide 2 |
   | `Name_s1.jpg`, `Name_s2.jpg`, … | one image per slide |

2. Put all of them in the event folder. The file name becomes the title, so it has to differ from the other
   templates in that folder.
3. Free template: rename only the recipe to `Name_F.json`. Without `_F` it is Pro. Free carousels can have at
   most 10 slides.
4. Check it:

   ```bash
   python3 scripts/generate_carousel_index.py --check
   ```

5. Optional, for search: write the list, then tag the new covers.

   ```bash
   python3 scripts/generate_carousel_index.py
   ```

   ```bash
   python3 scripts/autotag_assets.py --kinds carousels
   ```

6. Push. CI writes both lists and publishes.

A carousel with a problem is left out, with the reason, and everything else is still published. In GitHub
Actions the reason is on the run's page.

## Order

`store_order.json` orders both kinds: `top`, `packs`, then `templates` inside a pack. Everything not listed
follows A–Z, with the carousels spread evenly among the regular templates.

## Take a regular template away

Add `Folder/Name` to `withdrawn` in `store_order.json`. It leaves the Store and Home, and an event without other
templates goes with it. Never delete or rename the files: phones with an older list still ask for them.

## Notifications

A new event folder notifies people when it has regular templates. A folder with only carousels doesn't,
because people on older versions couldn't open them.

## See it in the Simulator before publishing

Write the lists, serve this repository, then start the app with
`-debug.otaContentBaseOverride http://localhost:8791 -debug_carousel_enabled YES` and pull to refresh in the
Template Store.

```bash
python3 -m http.server 8791
```
