# Nolte Stundenbericht – Odoo 19 Community und Enterprise

Mobile Einsatzberichte mit mitarbeiterbezogenen Zeiten, Material, Fotos,
Kundenbestätigung und Übergabe an Verkauf und Spesenbericht.

## Version 19.0.1.3.17

- Einsatzbeginn und Einsatzende in Planung und Serviceeinsatz-Assistent. Angegebene Zeiträume erscheinen als ganztägiger Termin im Odoo-Kalender. Änderungen aktualisieren denselben Termin und seine internen Teilnehmer, ohne Einladungs-E-Mails zu versenden. Ohne Datum entsteht kein Termin.

- Direkt in Aussendienst angelegte Aufgaben erzeugen automatisch genau einen vorbereiteten Einsatzbericht. Unbesetzte und undatierte Aufträge bleiben möglich. Serviceeinsatz-Assistent und mobile Anlage erzeugen keine zusätzlichen Berichte.

- Einheitlicher Kunde in der Serviceplanung; vorhandene alternative Kundenfelder werden mit dem normalen Kundenfeld abgeglichen.
- Planung und offene Stundenberichte gleichen Kunde, Einsatzort, Ansprechpartner vor Ort und Maschinendaten ab. Widersprüche werden vor dem Speichern gemeldet; bestätigte Fassungen bleiben unverändert.
- Beim Bearbeiten haben gespeicherte Berichtsdaten Vorrang vor leeren Planungsvorgaben. Serverseitige Stammdatenänderungen erhöhen die Berichtsrevision zum Schutz vor älteren Geräteentwürfen.

- Kunden-E-Mail beim Anlegen und in der mobilen Erfassung ergänzen. Fehlt eine Adresse beim Versand oder bei der Unterschriftsanfrage, kann sie vor dem normalen Odoo-E-Mail-Dialog eingetragen werden. Kontaktstamm und bestätigte Berichtsfassung bleiben unverändert.
- Monteure können bestätigte Kunden-PDFs auch im Backend versenden.

- Zentral verwaltete, optional einfügbare und anschließend editierbare Arbeitsvorlagen.
- Ein zentraler **Einsatzabschluss** je Unternehmen unter Konfiguration. Neue Berichte übernehmen die Vorgabe automatisch; Monteure können eigene Prüfpunkte ergänzen. Bestehende interne Einträge bleiben gespeichert und privat.
- Ankreuzbare **Pauschalen** mit zentral hinterlegten Artikeln. Jede Auswahl wird einmal je Bericht ins Angebot übertragen und regulär abgerechnet. Im Kunden-PDF erscheinen nur Namen mit angekreuztem Kästchen.
- E-Mail-Absender zeigt den verantwortlichen Mitarbeiter mit der Firmenadresse. Antworten gehen an seine dienstliche Adresse, ersatzweise Benutzer- oder Firmenadresse. Die Servicekopie bleibt erhalten.
- Kilometerfelder ohne Pfeile; Scrollen verändert keine Kilometerwerte.
- Automatische lokale Sicherung. Beim Öffnen von **Unterschrift** wird der aktuelle Bericht automatisch übertragen; bei Fehlern bleibt der lokale Entwurf erhalten. Keine separaten Speicher-/Synchronisationsbuttons mehr.
- Aufgeräumte Tagesaktionen in zwei Zeilen und Kopierdialog für Folgetag oder mehrere Mitarbeiter. Vorhandene Zeiten werden nicht überschrieben; Übernachtungen werden nicht kopiert.
- Serviceeinsätze ohne Termin oder Monteur anlegen; ein Termin setzt den Einsatz auf „Einsatz geplant“.
- Freie Einsätze aus dem Projekt „Aussendienst“ übernehmen und vorbereitete Berichte weiterverwenden.
- Auftragsauswahl als „Kunde · Auftragstitel“; abgeschlossene und archivierte Einsätze werden ausgeblendet.
- Einzelne Berichte und vollständige Einsätze archivieren und manuelle Archivierungen zurücknehmen.
- Pausen werden bei der Spesenübergabe auch innerhalb durchgehender Arbeitsblöcke abgezogen; überlappende Pausen und bereits freie Zeitlücken zählen nur einmal. Bestehende Spesen werden nicht automatisch neu berechnet.
- BMF-Land und Ortszuschlag aus der zentralen Spesentabelle, im Backend passend zum Einsatzjahr auswählbar.
- Firmensuche in manuellen Berichten sowie neue Einsatzorte über die Kontaktverwaltung anlegen.
- Direkte Navigation zwischen Planung und Stundenbericht; manuelle mobile Berichte erzeugen einen Einsatzauftrag.
- Korrekte PDF-Sonderzeichen; nach dem E-Mail-Versand öffnet sich der zugehörige Einsatzbericht.
- Technische Anwesenheits-/Verkaufsverknüpfungen im Backend nur mit den jeweiligen Standardrechten anzeigen; neue Berichte bleiben auch ohne diese Rechte lesbar.
- Monteure direkt in der Berichtsliste sichtbar, ohne doppelte Namen bei mehreren Einsatztagen.
- Kundenhistorie, Archiv und Konfigurationsmenü.
- PDF-Vorschau vor der Kundenbestätigung; Versand mit editierbarem Odoo-E-Mail-Dialog.
- Online-Unterschrift ohne Enterprise-Modul `sign`: befristeter Kundenlink,
  eingefrorene Berichtsfassung und PDF-Rücklauf als Alternative.
- Auftragsauswahl mit Auftragsnummer und Kundenname sowie Suche nach beiden Angaben. Übernahme auch in bestätigte Verkaufsaufträge. Bei der Freigabe werden gesperrte Aufträge mit den normalen Verkaufs-Schreibrechten vorübergehend entsperrt und anschließend wieder gesperrt. Bei Fehlern wird die gesamte Übernahme zurückgenommen. Stornierte oder fremde Kunden-/Unternehmensaufträge bleiben geschützt.
- Gegen wiederholte Übernahme geschützte Verkaufsübergabe und kompakte Auftragsnotiz.

## Abhängigkeiten

Zusätzlich zu den im Manifest aufgeführten Odoo-Modulen werden
`nolte_spesenbericht` und `nolte_overtime_billing` benötigt. Der gemeinsame
Zeitverteiler befindet sich ab Version 19.0.1.5.6 im CSV-/Überstundenmodul.

## Installation und Update

1. Datenbank, Filestore und bisherigen Quellcode konsistent sichern.
2. Alle Abhängigkeiten im tatsächlich geladenen Addons-Pfad bereitstellen.
3. Bei angehaltenem regulärem Odoo-Dienst die Module
   `nolte_overtime_billing,nolte_stundenbericht` gezielt aktualisieren.
4. Odoo starten und Anmeldung, Eingabe, Rechte und PDF prüfen.

Keine Produktivdaten, Filestores, Zugangsdaten oder Sicherungen versionieren.
Ein Code-Rollback allein macht Datenbankänderungen nicht rückgängig.

## Online-Unterschrift einrichten

Unter **Stundenbericht → Konfiguration → Online-Unterschrift** eine öffentlich
erreichbare HTTPS-Adresse dieser Odoo-Instanz eintragen. Die Einstellung
`nolte_stundenbericht.signature_base_url` darf nicht auf Staging zeigen.
Ausgehenden E-Mail-Server, Kundenadresse und Unternehmens-/Serviceadresse prüfen.

Der Monteur öffnet den Standard-E-Mail-Dialog mit Kundenlink und PDF. Text und
Empfänger bleiben bearbeitbar. Bereits beim Öffnen wird die Kundenfassung
festgeschrieben; wird der Dialog verworfen, muss die Anfrage vor Änderungen
zurückgenommen werden. Links gelten 14 Tage und können widerrufen werden.
Eine unterschriebene Fassung kann nicht erneut unterschrieben werden.

## Zentrale Vorgaben nach dem Update

Unter **Konfiguration → Einsatzabschluss** die gemeinsamen Prüfpunkte pflegen.
Eine eindeutig vorhandene Kundencheckliste desselben Unternehmens wird beim
Update als Vorgabe erhalten. Interne Vorlagen werden niemals automatisch
kundensichtbar. Bei mehreren bisherigen Kundenvorlagen wird keine Auswahl
erraten; die zentrale Vorgabe ist dann vom Administrator einzurichten.

Unter **Konfiguration → Pauschalen** Bezeichnung und verkaufbaren Artikel
zuordnen. Preise, Steuern und Rechnungsstellung folgen der normalen
Odoo-Artikelkonfiguration. Staging-Berichte, Pauschalen und Preise werden beim
Code-Update nicht in Produktionsdatenbanken kopiert.

Die lokale Sicherung ersetzt kein Serverbackup. Beim Löschen von Browserdaten
können noch nicht übertragene Entwürfe verloren gehen. Für Übertragung und
Unterschrift ist eine Verbindung zum Server nötig.

Alternativ kann ein Prüfer das zurückgesendete unterschriebene PDF nach Prüfung
der passenden Berichtsfassung übernehmen. Nach Abschluss wird eine Kopie für
Kunde und Unternehmensadresse in die Odoo-Mailwarteschlange gestellt.

Die Funktion ist eine einfache elektronische Kundenbestätigung; sie ist keine
qualifizierte elektronische Signatur und benötigt kein Odoo Sign.

## Gemeinsame Tagesprüfung und Korrekturen

Mehrere Maschinenberichte desselben Mitarbeiters am selben Tag müssen vollständig
zusammen geprüft werden. Die Freigabe öffnet für Berichte desselben Kunden die
vorhandene gemeinsame Abrechnung; jeder Bericht behält seinen Verkaufsauftrag.
Überstunden werden über den gesamten Tag berechnet, die Auslöse höchstens einmal.
Fehlen Berichte in der Auswahl oder wurde ein anderer Bericht bereits übertragen,
wird die Übergabe mit einem Prüfhinweis gestoppt. Verschiedene Kunden an einem
Tag benötigen einen Abgleich im Büro.

Bestätigte Kundeninhalte und Zeitsegmente sind für direkte Änderungen gesperrt.
Für Änderungen ist die Rückgabe zur Korrektur mit erneuter Kundenbestätigung
vorgesehen. Die Versandadresse und interne Notizen bleiben bearbeitbar.
Interne Rückfahrten werden einem Mitarbeiter und einem vorhandenen Einsatztag
zugeordnet. Beim Speichern werden Spesen und Anwesenheit erneut abgeglichen;
Konflikte mit geschützten oder manuellen Daten werden weiterhin angezeigt.

## Prüfungen

Die Transaktionstests `TestOnlineSignature` prüfen eingefrorene Inhalte,
Widerruf, Ablauf, Einmaligkeit, PDF-Erzeugung und eingeschränkte Einstellungen.
Sie gehören ausschließlich auf eine Testdatenbank. Ein bestandener Test der
Mailwarteschlange bestätigt keine Zustellung durch den externen Mailanbieter.

Einem Einsatzbericht können nur Aufgaben mit Projekt zugeordnet werden.
Private Aufgaben bleiben für persönliche Arbeit verfügbar; die Zuordnung zum
Einsatzbericht verlangt zuerst ein Projekt, normalerweise **Aussendienst**.
Bei verknüpften Aufgaben kann das Projekt nicht entfernt werden. Die Prüfung
gilt auch für Importe und direkte Schnittstellenaufrufe.

## Begonnene Berichte am nächsten Tag fortsetzen

Die App sichert Eingaben weiterhin lokal unter dem bestehenden Speicherschlüssel
und bei Verbindung automatisch zusätzlich auf dem Server. Die Serversicherung
enthält auch unvollständige Zeitzeilen und löst keine Abrechnung, Spesen- oder
Anwesenheitsübergabe aus. Vorgemerkte, eindeutig zugeordnete Fotos werden bei
Verbindung ebenfalls hochgeladen. Erst die geprüfte vollständige Übertragung
vor der Unterschrift übernimmt die Angaben in die normalen Berichtspositionen.

Unter **Berichte → Offene Berichte weiterbearbeiten** bleiben offene Entwürfe
unabhängig vom Einsatztag und zusätzlich zur Liste der letzten fertigen Berichte
verfügbar. Die Liste wird nach Sicherungen und beim erneuten Öffnen aktualisiert.
Eine ausdrücklich begonnene neue Meldung bleibt ein eigener Bericht; die erneute
Auswahl eines Auftrags bietet ansonsten den vorhandenen eigenen Entwurf an.

Beim Schließen oder Ausblenden der App wird der aktuelle Eingabestand sofort
lokal gesichert. Ohne Verbindung steht nur die lokale Kopie zur Verfügung; die
App zeigt diesen Zustand an und versucht die Serversicherung nach der Rückkehr
ins Netz erneut. Bestehende Safari/Home-Bildschirm-Speicher bleiben erhalten.
Lokale Kopien eines anderen angemeldeten Mitarbeiters werden nicht übernommen.
Bei abweichenden Fassungen auf mehreren Geräten wird die lokale Kopie bewahrt
und ein Hinweis zum Abgleich angezeigt, statt neuere Serverdaten zu überschreiben.
