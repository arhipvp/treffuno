import type { Locale } from "./i18n";

export function materialsCopy(locale: Locale) {
  return locale === "de" ? {
    album: "Fotoalbum", files: "Dateien", choose: "Datei auswählen", progress: "Wird hochgeladen",
    scan: "Datei wird geprüft", ready: "Datei bereit", remove: "Entfernen", save: "Speichern",
    failed: "Datei konnte nicht verarbeitet werden.", quota: "Für diese Datei ist kein Speicherplatz verfügbar.",
    caption: "Bildunterschrift", date: "Aufnahmedatum", empty: "Noch keine Fotos.", add: "Foto hinzufügen",
    up: "Nach oben", down: "Nach unten", order: "Reihenfolge speichern", reason: "Begründung",
    cover: "Titelbild", avatar: "Profilbild", download: "Herunterladen", retry: "Erneut versuchen",
    close: "Schließen", confirmRemove: "Diese Datei entfernen?",
    malware: "Die Sicherheitsprüfung hat Schadsoftware erkannt.",
    active: "Das Dokument enthält aktive Inhalte.",
    tooLarge: "Die Datei überschreitet die zulässige Größe.",
    format: "Dateityp oder Dateiinhalt wird nicht unterstützt.",
    conflict: "Der Eintrag hat sich geändert. Prüfe die aktuelle Fassung.", unavailable: "Die Datei ist nicht verfügbar.",
  } : {
    album: "Photo album", files: "Files", choose: "Choose file", progress: "Uploading",
    scan: "Checking file", ready: "File ready", remove: "Remove", save: "Save",
    failed: "The file could not be processed.", quota: "There is no storage space for this file.",
    caption: "Caption", date: "Date taken", empty: "No photos yet.", add: "Add photo",
    up: "Move up", down: "Move down", order: "Save order", reason: "Reason",
    cover: "Cover image", avatar: "Profile image", download: "Download", retry: "Try again",
    close: "Close", confirmRemove: "Remove this file?",
    malware: "The security check detected malware.",
    active: "The document contains active content.",
    tooLarge: "The file exceeds the allowed size.",
    format: "The file type or content is unsupported.",
    conflict: "The entry changed. Review the current version.", unavailable: "The file is unavailable.",
  };
}
