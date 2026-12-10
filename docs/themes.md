# Themes

**Theme** in the header lists the built-in themes (dark, light, blue, green, seafoam, neon purple, and daylight) with a small preview of each. A pick is kept in that browser only, so a kiosk screen and a phone can each have their own.

**Daylight** is a light theme for bright rooms and phones outdoors: quiet ink and paper colors, one cobalt blue for everything that is on the air (a local or network transmitter, a keyed connection, a live Last heard row), and red only for warnings and errors. Its text meets WCAG AA contrast, including the status colors on their tinted banners. The stock theme is still dark; an admin can make Daylight the site default (below).

**New custom theme** starts from the theme in use, has an optional **Font** (a font family name, such as `Club Sans`; blank keeps the stock font), and opens a color picker for the page colors (background, panels, borders, text, buttons) and the status colors (local, network, telemetry, playback, connected, transmitting, favorite activity, idle, warnings). **Transmitting** is the keyed connection row on a node card and the live last-heard row, so you can make the talking node stand out. The page changes as you pick, and a note appears when text would be hard to read. Custom themes have **Edit**, **Export**, and **Delete** buttons. Export saves a small `.json` file that anyone can bring into their own browser with **Import a theme file**.

Admins also see **Site default**: **Use my current theme for everyone** makes the theme in use the default for every browser that has not picked one, including people who are not logged in. **Go back to the stock dark theme** clears it. The site default is kept in `smelite.db`, so it is part of the users group in a [settings backup](backup.md).

## Site stylesheet and fonts

A site can add its own CSS without changing SM-Elite's files: put it in `/etc/sm-elite/custom.css` (or set `stylesheet` in the `[site]` section of `smelite.ini` to another path; relative paths are beside `smelite.ini`). When the file exists, the page loads it after its own CSS, so its rules win; with no file the page is unchanged. Changes show on the next page load; no restart is needed.

Font files go in a `fonts` folder beside the stylesheet (`/etc/sm-elite/fonts/`). The page serves `.woff2`, `.woff`, `.ttf` and `.otf` files from there and nothing else. Point an `@font-face` at them with a relative URL, then name the family in a custom theme's **Font**:

```css
@font-face {
  font-family: "Club Sans";
  src: url("fonts/club-sans.woff2") format("woff2");
  font-display: swap;
}
```

The stylesheet and fonts come from the dashboard's own address, with its usual security headers. The page's content security policy blocks anything from another site, so `@import` of remote CSS, web fonts from a font service, and remote images in the stylesheet do not load: copy what you need into `/etc/sm-elite/`. A theme's font that the stylesheet doesn't supply falls back to the stock font, or to the same font if the browser's computer happens to have it installed.
