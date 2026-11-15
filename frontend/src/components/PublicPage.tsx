import Link from "next/link";
import { copy, type Locale } from "@/lib/i18n";
import { legalText, publicCopy, type LegalRoute, type PublicRoute, url } from "@/lib/public-site";

const help = {
  de: [
    ["Ein privates Treffen anlegen", "Erstelle nach der E-Mail-Bestätigung eine Veranstaltung. Datum und Ort kannst du später ergänzen. Lade weitere Konten oder Gäste über einen persönlichen Link ein."],
    ["Als Gast zusagen", "Öffne deinen Einladungslink und antworte ohne Konto. Der Link ist persönlich. Die gemeinsame Arbeitsfläche steht eingeladenen Konten nach dem Beitritt zur Verfügung."],
    ["Gemeinsam vorbereiten", "Stimmt über Termine ab, plant Programmpunkte und verteilt Aufgaben oder Getränke. Die Organisierenden legen fest, was Teilnehmende sehen und bearbeiten dürfen."],
    ["Ausgaben und Überweisungen", "Erfasst Ausgaben in Euro und prüft, welche Anteile bestätigt sind. Überweisungen geschehen außerhalb von Treffuno. Erfasste Zahlungen werden vom Empfänger bestätigt."],
    ["Fotos und Erinnerungen", "Dateien und Fotos sind in den Bereichen verfügbar, für die du Zugriff hast. Im Konto kannst du Benachrichtigungen und Kalender-E-Mails einstellen."],
    ["Daten und Kontolöschung", "Unter Datenschutz und Daten findest du den Export und die Kontolöschung. Nach dem Löschantrag bleiben sieben Tage für Export und Übergabe eigener Veranstaltungen."],
  ],
  en: [
    ["Create a private gathering", "Create an event after confirming your email. Add the date and venue later. Invite other accounts or guests using a personal link."],
    ["Respond as a guest", "Open your personal invitation and respond without making an account. Invited accounts can join the shared workspace."],
    ["Prepare together", "Vote on dates, make a programme and share tasks or refreshments. Organisers decide which areas participants can view and edit."],
    ["Expenses and transfers", "Record expenses in euros and check which shares have been approved. Payments take place outside Treffuno. Recipients confirm recorded transfers."],
    ["Photos and reminders", "Files and photos are available in the areas you can access. In your account you can manage notifications and calendar emails."],
    ["Data and account deletion", "Privacy and data contains the export and deletion controls. After requesting deletion you have seven days to export your data and hand over events you own."],
  ],
} as const;

export async function LegalLinks({locale}: {locale: Locale}) {
  const [notice,privacy]=await Promise.all([legalText(locale,"legal"),legalText(locale,"privacy")]);
  return <>
    {notice&&<Link href={url(locale, "legal")}>{locale === "de" ? "Impressum" : "Legal notice"}</Link>}
    {privacy&&<Link href={url(locale, "privacy")}>{locale === "de" ? "Datenschutz" : "Privacy"}</Link>}
  </>;
}

function Picnic({locale}: {locale: Locale}) {
  const t = copy[locale], de = locale === "de";
  const euro = new Intl.NumberFormat(de ? "de-DE" : "en-IE", {style:"currency",currency:"EUR"});
  return <>
    <div className="demo-banner">{t.demoLabel}</div>
    <div className="panel">
      <h2>{t.prep}</h2>
      <ul>{[t.demoTask1,t.demoTask2,t.demoTask3].map(task => <li key={task}>{task}</li>)}</ul>
      <p>{de ? "Die Gruppe stimmt über Samstag oder Sonntag ab." : "The group votes for Saturday or Sunday."}</p>
    </div>
    <div className="panel">
      <h2>{de ? "So ändern bestätigte Anteile den Saldo" : "How approved shares affect balances"}</h2>
      <p>{de ? "Alex bezahlt 30 € für drei Personen. Alex und Kim haben bestätigt. Sams Anteil von 10 € steht zunächst aus." : "Alex pays €30 for three people. Alex and Kim have approved their shares. Sam’s €10 share is initially pending."}</p>
      <table><thead><tr><th scope="col">Person</th><th scope="col">{de ? "Vor Sams Bestätigung" : "Before Sam approves"}</th><th scope="col">{de ? "Nach Sams Bestätigung" : "After Sam approves"}</th></tr></thead>
        <tbody>{[["Alex",10,20],["Kim",-10,-10],["Sam",0,-10]].map(([name,before,after]) => <tr key={name}><th scope="row">{name}</th><td>{euro.format(Number(before))}</td><td>{euro.format(Number(after))}</td></tr>)}</tbody>
      </table>
      <p>{de ? "Der positive Saldo zeigt, wie viel Alex noch erhält. Die tatsächliche Ausgabe bleibt 30 €." : "The positive balance shows what Alex is owed. The original expense stays €30."}</p>
    </div>
  </>;
}

export default async function PublicPage({locale, route}: {locale: Locale; route: PublicRoute | LegalRoute}) {
  const t = copy[locale], de = locale === "de", other = de ? "en" : "de";
  const isLegal = route === "legal" || route === "privacy";
  const legal = isLegal ? await legalText(locale, route) : null;
  const [title, description] = isLegal ? [
    route === "legal" ? (de ? "Impressum" : "Legal notice") : (de ? "Datenschutzerklärung" : "Privacy notice"), "",
  ] : publicCopy[locale][route];
  return <>
    <a className="skip-link" href="#main">{de ? "Zum Inhalt" : "Skip to content"}</a>
    <header className="header">
      <Link href={url(locale)} className="brand" aria-label="Treffuno"><span className="brand-mark" aria-hidden="true"><i/><i/></span>treffuno<span className="brand-dot">.</span></Link>
      <nav aria-label={de ? "Hauptnavigation" : "Main navigation"}>
        <Link className="nav-help" href={url(locale,"help")}>{t.help}</Link>
        <Link className="language" href={url(other,route)} lang={other} hrefLang={other}>{other.toUpperCase()}</Link>
        <Link className="button nav-button" href={url(locale,"auth/login")}>{t.login}</Link>
      </nav>
    </header>
    <main id="main"><section className="reading-page">
      <h1>{title}</h1>
      {description && <p className="lead">{description}</p>}
      {legal && <div className="panel legal-text">{legal.split(/\r?\n\s*\r?\n/).map((paragraph,index) => <p key={index}>{paragraph}</p>)}</div>}
      {route === "" && <div className="panel">
        <h2>{de ? "Vom ersten Vorschlag zum gemeinsamen Treffen" : "From the first idea to getting together"}</h2>
        <p>{de ? "Lade Gäste ein, stimmt euch ab und behaltet Aufgaben, Mitbringliste und Kosten im Blick. Persönlich eingeladene Gäste können ohne Konto antworten." : "Invite guests, agree on a date and keep track of tasks, what to bring and what everyone owes. Guests with a personal invitation can respond without an account."}</p>
        <div className="action-row"><Link className="button primary" href={url(locale,"auth/register")}>{t.start}</Link><Link className="text-link" href={url(locale,"help")}>{t.help}</Link></div>
      </div>}
      {route === "" && <div className="panel">
        <p className="demo-banner">{t.demoLabel}</p>
        <h2>{t.demoTitle}</h2><p>{t.demoIntro}</p>
        <Link className="text-link" href={url(locale,"example")}>{t.example}</Link>
      </div>}
      {route === "help" && <>
        {help[locale].map(([heading,content]) => <section className="panel" key={heading}><h2>{heading}</h2><p>{content}</p></section>)}
        <div className="action-row"><Link className="button primary" href={url(locale,"auth/register")}>{t.start}</Link><Link className="text-link" href={url(locale,"example")}>{t.example}</Link></div>
      </>}
      {route === "example" && <><Picnic locale={locale}/><Link className="text-link" href={url(locale,"help")}>{t.help}</Link></>}
    </section></main>
    <footer><Link className="footer-brand" href={url(locale)}>treffuno.</Link><p>{t.footer}</p><LegalLinks locale={locale}/><Link href={url(locale,"help")}>{t.help}</Link></footer>
  </>;
}
