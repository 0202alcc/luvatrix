# Nomic brand font (Switzer)

- **Family:** Switzer (Indian Type Foundry / Fontshare)
- **Source in monorepo:** `apps/drive-next/src/lib/link-preview/assets/Switzer-*.ttf`
  and `apps/docs/src/lib/og/fonts/Switzer-600.ttf`
  (same cuts as `apps/drive-next/public/fonts/switzer/` + revit-addin Assets/Fonts)
- **License:** Fontshare Free Font EULA — see `FFL.txt` in this folder
- **Runtime:** Luvatrix Metal scene text loads these via `LUVATRIX_FONT_DIRS`
  (Pillow/FreeType glyph atlas). UIAppFonts / CTFontManager is not required
  for scene chrome; files ship inside `luvatrix_app/assets/fonts` in the iOS
  PyPackages bundle.
