# Editing the personas

A persona is the person one of Footfall's testers plays. It has a device, a language, a text size, and a way of using an app. Footfall ships twelve personas in [`footfall/data/personas.toml`](../footfall/data/personas.toml) and the devices they use in [`footfall/data/devices.toml`](../footfall/data/devices.toml). You can edit both files or replace them. Because they are part of the `footfall` image, a change reaches a run once you build the image again.

An app's manifest lists its personas by id in `test.personas`. `footfall run --personas` replaces that list for one run. The scripted checks run for the same personas on their devices.

## The devices

A persona uses one of the nine devices in `footfall/data/devices.toml`.

| Field | What it holds |
|---|---|
| `name` | The name a persona uses for the device, such as `iPhone SE` |
| `playwright` | The name of a [Playwright](https://playwright.dev/) device descriptor. It sets the screen size, the pixel density, touch, and the user agent |
| `engine` | `chromium` or `webkit`. It must be the descriptor's own browser |
| `kind` | `phone`, `tablet`, or `laptop` |

WebKit stands in for Safari. Chromium stands in for Chrome.

| Device | Descriptor | Engine | Kind | Width in CSS pixels | Touch |
|---|---|---|---|---|---|
| iPhone SE | `iPhone SE` | WebKit | Phone | 320 | Yes |
| iPhone 13 | `iPhone 13` | WebKit | Phone | 390 | Yes |
| Pixel 5 | `Pixel 5` | Chromium | Phone | 393 | Yes |
| Pixel 7 | `Pixel 7` | Chromium | Phone | 412 | Yes |
| Galaxy S9+ | `Galaxy S9+` | Chromium | Phone | 320 | Yes |
| iPad | `iPad (gen 7)` | WebKit | Tablet | 810 | Yes |
| iPad Mini | `iPad Mini` | WebKit | Tablet | 768 | Yes |
| Laptop (Safari) | `Desktop Safari` | WebKit | Laptop | 1,280 | No |
| Laptop (Chrome) | `Desktop Chrome` | Chromium | Laptop | 1,280 | No |

The scripted checks look for touch targets under 44 by 44 pixels only on a device with touch.

## The fields of a persona

| Field | What it holds |
|---|---|
| `id` | What the persona tests, such as `largest-text`. Up to 32 lower-case letters, digits, and hyphens, starting with a letter |
| `profile` | What the person needs and how they use an app, in a sentence or two |
| `goal` | What the person sets out to do |
| `device` | A `name` from the devices file |
| `locale` | A language tag such as `en-GB`, `zh-Hant-TW`, or `es-419` |
| `timezone` | A time zone such as `Europe/London` |
| `color_scheme` | `light` or `dark` |
| `reduced_motion` | `true` when the person asks apps for less motion |
| `text_scale` | How large the text is, from 0.5 to 3.0. 1.0 is the usual size |
| `geolocation` | Optional. Where the person is, as `[latitude, longitude]` |
| `allow_location` | `false` when the person refuses an app's request for their location |

The tester's prompt gives it the profile and the goal. Describe a need and a situation. Leave out age, job, background, and character. The profile of `right-to-left` is "You read Arabic and expect every page to run from right to left."

Footfall opens each persona's browser context with its device, language, time zone, colour scheme, and motion setting. A browser has no setting like a phone's text size. Footfall scales the page's root font size by `text_scale` instead. The tester's prompt gives the text size and says how Footfall approximates it.

The browsers reach each copy of the app over plain HTTP. A browser offers no location to a page served that way. An app that asks for a location is tested as if the persona refused it ([issue #8](https://github.com/Negroni-Venture-Studios/footfall/issues/8)).

No persona may have the id `checks` because the scripted checks use a copy of the app by that name.

A run has at most 12 personas. `FOOTFALL_MAX_PERSONAS_PER_RUN` allows up to 32 when `FOOTFALL_MAX_PERSONAS_AT_ONCE` is at least as high. A run whose manifest and command name no personas gets the instance's default personas from Settings. When Settings sets none, it gets every persona in the file, cut to the number a run allows.

Footfall reads both files each time it starts a run. It refuses a missing or unknown field, a duplicate id or name, and a value out of range. Its message gives the file, the entry, and the problem.

## The twelve personas

| Persona | Device | Language | Text size | Theme | What it tests |
|---|---|---|---|---|---|
| `largest-text` | iPhone SE | Swedish | 200% | Dark | Every button readable and in reach at the largest text |
| `low-vision` | Pixel 7 | English (US) | 200% | Light | Reading every screen without zooming |
| `edge-cases` | iPad | German | 100% | Dark | Breaking the app with odd input once the main task works |
| `right-to-left` | Pixel 7 | Arabic (Egypt) | 115% | Light | Text, icons, and arrows mirrored from right to left |
| `in-a-hurry` | Laptop (Safari) | English (UK) | 100% | Light | The main task in as few steps as possible |
| `first-visit` | iPhone SE | English (UK) | 130% | Light | Plain words, and setting up without help |
| `one-handed` | Pixel 5 | Japanese | 100% | Dark | The main task over several short visits |
| `tablet-layout` | iPad Mini | Spanish | 100% | Light | Whether the layout makes good use of a larger screen |
| `skims` | Pixel 7 | English (US) | 100% | Dark | Reaching the main feature fast and skipping the text |
| `less-motion` | iPhone 13 | French | 100% | Light | Reduced motion, a refused location, and misaligned pixels |
| `long-labels` | Laptop (Chrome) | Russian | 100% | Dark | Clumsy wording and labels that do not fit |
| `unusual-text` | Galaxy S9+ | Turkish | 100% | Dark | Turkish letters, emoji, and very long text |

## What depends on them

[`tests/test_personas.py`](../tests/test_personas.py) checks the coverage. A change that breaks one of these fails it.

- There are twelve personas. Their profiles and goals are under 140 characters.
- Every device is in Playwright with the engine the devices file gives it.
- Between them the personas have a phone no wider than 375 pixels, a tablet, a laptop, light and dark, a text scale of 2.0 or more, and reduced motion. Their languages include Arabic, German, Japanese, and Swedish.
- `largest-text` uses an iPhone SE. `right-to-left` has a text scale of 1.15. Every persona has a location.
- `less-motion` is the only persona that asks for reduced motion or refuses its location.
- The profiles that mention large text are those of `largest-text`, `low-vision`, and `first-visit`. Each has a text scale above 1.0.

[Tiny Tasks](../demo-app/README.md) has twelve planted bugs. [demo-app/BUGS.md](../demo-app/BUGS.md) says which personas should find each one. A change to one of these personas can make that file wrong.

- `largest-text` and `low-vision` should find the header cut off at 200% text.
- `largest-text` and `first-visit` should find the toolbar too wide for an iPhone SE.
- `largest-text` and `skims` should find the dark task text in dark mode and the tiny delete button on a phone.
- `right-to-left` expects the day before the month in a date. So do `long-labels` and `edge-cases`.
- `skims` and `unusual-text` should find that an empty task can be added.
- `edge-cases` and `unusual-text` are the only personas who set out to break things or try odd input. A tester meets bug 1 by mistyping on purpose.
- `less-motion` may notice the settings button that has no name.

[`tests/test_demo_app.py`](../tests/test_demo_app.py) checks that the personas in BUGS.md and in the demo's manifest are real. It also checks that `edge-cases` and `unusual-text` are named under bug 1.

The isolation tests drive `largest-text` in WebKit and `low-vision` in Chromium. Keep each on a device of that engine.
