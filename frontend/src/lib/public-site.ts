import { readFile } from "node:fs/promises";
import type { Metadata } from "next";
import type { Locale } from "./i18n";

export const origin = "https://treffuno.de";
export const publicRoutes = ["", "help", "example"] as const;
export type PublicRoute = typeof publicRoutes[number];
export const legalRoutes = ["legal", "privacy"] as const;
export type LegalRoute = typeof legalRoutes[number];

export const publicCopy = {
  de: {
    "": ["Private Treffen gemeinsam planen", "Einladungen, Termine, Aufgaben und Ausgaben für euer privates Treffen an einem Ort."],
    help: ["Hilfe zur Veranstaltungsplanung", "Vom Einladen und Abstimmen bis zu Kosten, Fotos und dem Export deiner Daten."],
    example: ["Beispiel: Ein Picknick gemeinsam planen", "Ein fiktives Picknick zeigt Aufgaben, eine Abstimmung und eine Kostenaufteilung."],
  },
  en: {
    "": ["Plan private gatherings together", "Manage invitations, dates, tasks and expenses for your private gathering in one place."],
    help: ["Help with planning a gathering", "From invitations and polls to expenses, photos and exporting your data."],
    example: ["Example: Planning a picnic together", "A fictional picnic shows shared tasks, a poll and how expense splitting works."],
  },
} satisfies Record<Locale, Record<PublicRoute, [string, string]>>;

export function url(locale: Locale, route = "") {
  return "/" + locale + (route ? "/" + route : "");
}

export function publicationEnabled() {
  return process.env.TREFFUNO_PUBLICATION === "1" && process.env.APP_ENV === "production";
}

export function publicMetadata(locale: Locale, route: PublicRoute): Metadata {
  const [title, description] = publicCopy[locale][route];
  if (!publicationEnabled()) return {title, description, robots: {index: false, follow: false}};
  return {
    title, description, robots: {index: true, follow: true},
    alternates: {
      canonical: origin + url(locale, route),
      languages: { de: origin + url("de", route), en: origin + url("en", route), "x-default": origin + url("de", route) },
    },
  };
}

export async function legalText(locale: Locale, route: LegalRoute) {
  if (!process.env.TREFFUNO_LEGAL_DIR) return null;
  try {
    const text = (await readFile(process.env.TREFFUNO_LEGAL_DIR + "/" + locale + "-" + route + ".txt", "utf8")).trim();
    return text || null;
  } catch {
    return null;
  }
}
