# Third-party notices

Keep [the bundled license notices](app/static/vendor/licenses.txt) with the web assets when redistributing Joju. The [npm lockfile](package-lock.json) pins the build dependencies.

| Web asset | License and source |
| --- | --- |
| Alpine.js and Focus 3.17.6 | [Alpine MIT](https://github.com/alpinejs/alpine/blob/v3.17.6/LICENSE.md) |
| Alpine's embedded Vue shared and reactivity modules 3.5.41 | [Vue MIT](https://github.com/vuejs/core/blob/v3.5.41/LICENSE) |
| Focus dependencies | MIT for [focus-trap 8.0.0](https://github.com/focus-trap/focus-trap/blob/master/LICENSE), [tabbable 6.4.0](https://github.com/focus-trap/tabbable/blob/master/LICENSE) and the [Babel regenerator helper](https://github.com/babel/babel/blob/main/packages/babel-helpers/LICENSE) |
| Lucide icons 0.468.0 | ISC, including MIT-licensed Feather artwork |
| decimal.js 10.6.0 and Tailwind CSS 3.4.19 | MIT |
| Inter and [Source Serif 4](https://github.com/adobe-fonts/source-serif/blob/4.004R/LICENSE.md) via Fontsource | SIL Open Font License 1.1. Adobe reserves the font name “Source”. |

## Updating the bundle

Run `npm ci` and `npm run build` to rebuild the assets. To regenerate only the notices, run `node tools/assets.cjs --notices-only`.

[The asset script](tools/assets.cjs) reads package licenses and adds missing credits from upstream sources and font metadata. When upgrading, check the license blocks in the shipped JavaScript bundles. Their embedded versions can differ from the packages installed by npm. Update the reviewed versions, notices and this inventory together.

## Artwork and other distributions

The demo logo has a [local SVG source](tools/forma.svg) and a [PNG export](app/static/forma.png). [Brand assets](app/static/brand/) include Joju's wordmark and icons. The [brand export script](tools/brand.py) uses these and the [share card](tools/share.svg). Check rights to names and artwork before publishing a fork.

This inventory covers the web assets in this repository. For distributions containing Python packages, OCR models or system libraries, review the actual installed components and retain their notices. Start with [requirements.txt](requirements.txt) and the [Dockerfile](Dockerfile).
