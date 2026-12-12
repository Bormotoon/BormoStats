# Page tours

Use the launcher in the bottom right corner of the current page. The tour describes the active tab and the controls available for the current role. Switch tabs before starting a tour to explore another view. It never clicks through a form or changes a marketplace setting.

- **Close** opens a confirmation dialog. Closing without selecting the checkbox collapses the menu.
- Hiding the button stores `bormostats_hide_page_tours` in this browser. Sign in and open **Settings** in the sidebar to restore it.
- Completed page tours are stored locally in `bormostats_completed_tours` (no PII) and can be reset from the tour menu.
- Press `?` outside text inputs to open the tour menu, arrow keys to navigate steps, or `Escape` to exit.

## Adding a step

1. Set a stable `data-tour` attribute on the control or its container. Use the same attribute for a repeated action to highlight the first instance.
2. Add an entry to `steps.js` in the order a new user would work through the page. The fields are anchor, Russian title, Russian description, English title and English description.
3. Keep descriptions static. Guide.js renders description strings as HTML. Never interpolate API responses, user input, URLs or secrets.
4. Check the populated and empty views. The guide snapshots available anchors at startup. Each page needs a title anchor even when its data is missing.

Run `npm test` and `npm run test:e2e` in `frontend/`. Playwright serves a production build and mocks the API. See [the vendored library](../../vendor/guide.js/README.md) for version and license details.
