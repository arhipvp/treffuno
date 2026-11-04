import type { Locale } from "./i18n";
const words={
  preparation:["Vorbereitung","Preparation"],program:["Programm","Program"],tasks:["Aufgaben","Tasks"],polls:["Umfragen","Polls"],bring:["Wer bringt was mit?","Who brings what?"],
  intro:["Gemeinsam planen, abstimmen und Aufgaben verteilen.","Plan, decide and share the preparation."],
  myDuties:["Meine Vorbereitung","My preparation"],emptyDuties:["Aktuell keine Aufgaben oder Mitbringzusagen.","No current tasks or promises to bring anything."],
  create:["Hinzufügen","Add"],edit:["Bearbeiten","Edit"],remove:["Löschen","Delete"],empty:["Hier ist noch nichts eingetragen.","Nothing here yet."],
  title:["Titel","Title"],description:["Beschreibung","Description"],group:["Gruppe","Group"],location:["Ort","Location"],due:["Fällig am","Due"],priority:["Priorität","Priority"],normal:["Normal","Normal"],high:["Hoch","High"],taskState:["Aufgabenstatus","Task status"],
  open:["Offen","Open"],in_progress:["In Arbeit","In progress"],done:["Erledigt","Done"],cancelled:["Abgebrochen","Cancelled"],
  assignment:["Zuweisung","Assignment"],inherit:["Veranstaltungseinstellung","Event default"],accept:["Mit Annahme","Requires acceptance"],direct:["Direkt zuweisen","Assign directly"],
  assign:["Vorschlagen / zuweisen","Propose / assign"],assignee:["Verantwortliche Person","Responsible person"],unassigned:["Noch nicht vergeben","Unassigned"],claim:["Ich übernehme","I'll take this"],
  acceptTask:["Aufgabe annehmen","Accept task"],decline:["Ablehnen","Decline"],release:["Freigeben","Release"],complete:["Als erledigt markieren","Mark done"],start:["Beginnen","Start"],reopen:["Erneut öffnen","Reopen"],
  proposed:["Vorgeschlagen","Proposed"],accepted:["Angenommen","Accepted"],declined:["Abgelehnt","Declined"],released:["Freigegeben","Released"],
  question:["Frage","Question"],kind:["Art der Umfrage","Poll type"],date:["Datum","Date"],venue:["Ort","Location"],custom:["Freie Frage","Custom question"],
  mode:["Auswahl","Selection"],single:["Eine Antwort","One answer"],multiple:["Mehrere Antworten","Multiple answers"],option:["Option","Option"],addOption:["Option hinzufügen","Add option"],removeOption:["Letzte Option entfernen","Remove last option"],
  deadline:["Abstimmung endet","Voting deadline"],deadlineHint:["Der Termin schließt die Abstimmung automatisch, ohne einen Gewinner zu wählen.","The deadline closes voting automatically without selecting a winner."],
  draft:["Entwurf","Draft"],closed:["Geschlossen","Closed"],openPoll:["Abstimmung öffnen","Open voting"],closePoll:["Abstimmung schließen","Close voting"],
  vote:["Stimme speichern","Save vote"],withdraw:["Stimme zurückziehen","Withdraw vote"],votes:["Stimmen","Votes"],decide:["Entscheidung festhalten","Record decision"],pending:["Entscheidung noch offen","Decision pending"],decided:["Entschieden","Decided"],outside:["Entscheidung außerhalb der Optionen","Decision outside the options"],decisionNote:["Erläuterung der Entscheidung","Decision explanation"],
  apply:["Auf Veranstaltung anwenden","Apply to event"],applyHint:["Datum oder Ort werden erst nach dieser Bestätigung geändert.","The event date or location changes only after this confirmation."],
  frozen:["Nach der ersten Stimme bleiben Frage, Auswahl und Optionen unverändert.","After the first vote, the question, selection mode and options remain fixed."],
  required:["Benötigte Menge","Required quantity"],quantity:["Meine Menge","My quantity"],unit:["Einheit","Unit"],count:["Stück","Items"],litre:["Liter","Litres"],kg:["Kilogramm","Kilograms"],other:["Andere Einheit","Other unit"],
  note:["Hinweis","Note"],remaining:["Noch offen","Remaining"],committed:["Zugesagt","Promised"],fulfilled:["Mitgebracht","Brought"],promise:["Ich bringe mit","I'll bring this"],fulfill:["Als mitgebracht markieren","Mark brought"],undoFulfill:["Mitgebracht korrigieren","Correct brought status"],former:["Ehemalige teilnehmende Person","Former participant"],
  correction:["Bitte bestätige die Korrektur und gib einen Grund an.","Confirm the correction and provide a reason."],deleteHint:["Offene Zusagen werden freigegeben. Erledigtes bleibt im Verlauf erhalten.","Open promises will be released. Completed contributions remain in the history."],
  overlap:["Zeitliche Überschneidung mit einem anderen Programmpunkt.","This overlaps another program item."],up:["Nach oben","Move up"],down:["Nach unten","Move down"],
  shift:["Programm ausdrücklich verschieben","Explicitly reschedule program"],keep:["Programmzeiten beibehalten","Keep program times"],shiftHint:["Prüfe alle vorgeschlagenen Ortszeiten. Mehrdeutige Zeiten benötigen eine Auswahl.","Review every proposed local time. Repeated clock times require a choice."],noShift:["Ohne bisheriges Veranstaltungsdatum ist kein automatischer Vorschlag möglich.","An automatic shift needs an existing event date."],
  disabled:["Dieser Bereich ist ausgeschaltet. Die gespeicherten Inhalte bleiben erhalten.","This section is disabled. Saved content is preserved."],limited:["Nur deine Verpflichtung ist sichtbar. Du kannst sie weiterhin freigeben.","Only your own obligation is visible. You can still release it."],
  remainderError:["Diese Menge ist nicht mehr verfügbar. Bitte lade den aktuellen Stand.","That quantity is no longer available. Load the current version."],pollClosed:["Die Abstimmung ist geschlossen. Deine Eingabe bleibt erhalten.","Voting is closed. Your input has been kept."],
  integer:["Für Stückzahlen sind nur ganze Zahlen erlaubt.","Item counts must be whole numbers."],reasonRequired:["Bitte gib eine Begründung an.","Please provide a reason."],
  tasksCreate:["Aufgaben erstellen","Create tasks"],tasksEdit:["Alle Aufgaben bearbeiten","Edit all tasks"],tasksDelete:["Alle Aufgaben löschen","Delete all tasks"],tasksAssign:["Aufgaben zuweisen","Assign tasks"],tasksClaim:["Freie Aufgaben übernehmen","Claim unassigned tasks"],pollsManage:["Umfragen verwalten","Manage polls"],bringManage:["Mitbringliste verwalten","Manage bring list"],
} as const;
export type PreparationCopy={ [K in keyof typeof words]:string };
export function preparationCopy(locale:Locale):PreparationCopy {
  return Object.fromEntries(Object.entries(words).map(([key,value])=>[key,value[locale==="de"?0:1]])) as PreparationCopy;
}

export function parseQuantity(value:string,locale:Locale):string {
  const text=value.trim();
  const normalized=locale==="de"?text.replace(",","."):text;
  if(!/^\d+(?:\.\d{1,3})?$/.test(normalized))throw new Error("QUANTITY_INVALID");
  return normalized;
}
export function quantity(value:string,locale:Locale):string {
  // Formatting changes the separator only: the server's exact decimal is never rounded through a float.
  const [integer,fraction=""]=value.split("."),decimals=fraction.replace(/0+$/,"");
  const trimmed=integer+(decimals?"."+decimals:"");
  return locale==="de"?trimmed.replace(".",","):trimmed;
}
