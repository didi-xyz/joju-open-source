const {copyFileSync, mkdirSync, readFileSync, writeFileSync} = require("node:fs")
const assets = "app/static/"

// These packages contain notices absent from their npm LICENSE files. Recheck
// the upstream notices and embedded bundles before updating the versions here.
for (const [pkg, reviewed] of Object.entries({
  "alpinejs": "3.17.6",
  "@alpinejs/focus": "3.17.6",
  "@fontsource/source-serif-4": "5.3.2",
  "lucide": "0.468.0"
})) {
  const {version} = JSON.parse(readFileSync("node_modules/"+pkg+"/package.json", "utf8"))
  if (version !== reviewed) throw new Error("Review third-party notices for "+pkg+" "+version+" (see THIRD_PARTY.md)")
}

function license(pkg, file="LICENSE") {
  const text = readFileSync("node_modules/"+pkg+"/"+file, "utf8").replace(/\r\n/g,"\n").trimEnd()
  if (!text.includes("THE SOFTWARE") && !text.includes("SIL OPEN FONT LICENSE"))
    throw new Error("Missing full license terms for "+pkg)
  return text
}

// The Alpine packages ship only an SPDX identifier. The notices below use
// the standard MIT grant and disclaimer from the installed Tailwind license.
const tailwind = license("tailwindcss")
const grant = tailwind.indexOf("Permission is hereby granted")
if (grant < 0) throw new Error("Missing MIT permission notice")
const mit = copyright => "MIT License\n\n"+copyright+"\n\n"+tailwind.slice(grant)
const notices = [
  ["@fontsource/inter", license("@fontsource/inter")],
  ["@fontsource/source-serif-4",
    "Source Serif 4 SemiBold 4.004 (font name table)\n"+
    "© 2014 - 2021 Adobe Systems Incorporated (http://www.adobe.com/), with Reserved Font Name ‘Source’.\n\n"+
    "Fontsource package notice\n"+license("@fontsource/source-serif-4")],
  ["tailwindcss", tailwind],
  ["alpinejs and @alpinejs/focus", mit("Copyright © 2019-2025 Caleb Porzio and contributors")],
  ["@vue/shared and @vue/reactivity (in alpinejs)", mit("Copyright (c) 2018-present, Yuxi (Evan) You and Vue contributors")],
  ["focus-trap (in @alpinejs/focus)", license("focus-trap")],
  ["tabbable (in @alpinejs/focus)", license("tabbable")],
  ["Babel regenerator-runtime helper (in @alpinejs/focus)",
    mit("Copyright (c) 2014-present Sebastian McKenzie and other contributors\n"+
        "Copyright (c) 2014-present, Facebook, Inc. (ONLY ./src/helpers/regenerator* files)")],
  ["lucide", license("lucide")],
  ["Feather portions of Lucide", mit("Copyright (c) 2013-2022 Cole Bemis")],
  ["decimal.js", license("decimal.js","LICENCE.md")],
]
const licenses = notices.map(([name, text]) => name+"\n"+text).join("\n\n\n")+"\n"

mkdirSync(assets+"vendor", {recursive:true})
writeFileSync(assets+"vendor/licenses.txt",licenses)
if (process.argv.includes("--notices-only")) return

mkdirSync(assets+"fonts", {recursive:true})
for (const [file, source] of Object.entries({
  "alpine.js":"alpinejs/dist/cdn.min.js",
  "focus.js":"@alpinejs/focus/dist/cdn.min.js",
  "decimal.js":"decimal.js/decimal.js",
  "lucide.js":"lucide/dist/umd/lucide.min.js"
})) copyFileSync("node_modules/"+source, assets+"vendor/"+file)
for(const weight of [400,500,600,700])
  copyFileSync("node_modules/@fontsource/inter/files/inter-latin-"+weight+"-normal.woff2", assets+"fonts/inter-"+weight+".woff2")
copyFileSync("node_modules/@fontsource/source-serif-4/files/source-serif-4-latin-600-normal.woff2", assets+"fonts/source-serif-600.woff2")
