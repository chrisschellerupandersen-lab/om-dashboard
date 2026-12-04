/**
 * ORGANIC MARKET GREVE — Gmail Automatisering
 *
 * Overvåger Gmail for Shopbox salgsrapport-mails og sender
 * filen automatisk til Railway som opdaterer samlet.html
 * og til OM Dashboard.
 */

// ── KONFIGURATION ─────────────────────────────────────────────────────────────
const RAILWAY_URL    = 'https://bestilling-app-production.up.railway.app/api/opdater-rapport';
const DASHBOARD_URL  = 'https://om-dashboard-production-0f3a.up.railway.app/api/opdater-rapport';
const WEBHOOK_SECRET = 'INDSÆT_HEMMELIGHED_HER';   // ligger kun i Apps Script, ikke i repoet
// Matcher BÅDE det danske og det engelske rapportnavn (Shopbox omdøbte
// "Varesalgsrapport" → "Items Sales Report" d. 31/7-2026). {a b} = ELLER i Gmail-søgning.
const SØGEORD        = '{Varesalgsrapport "Items Sales Report"}';
const FRA_ADRESSE    = '';
const LABEL_NAVN     = 'rapport-sendt';
// Oprydning: behold de nyeste N behandlede rapporter (resten flyttes til papirkurv).
// De nyeste beholdes, så opdaterLøbende stadig kan genbruge et friskt download-link.
const BEHOLD_RAPPORTER = 5;

// ── HOVEDFUNKTION ─────────────────────────────────────────────────────────────
function tjekMail() {
  var label = GmailApp.getUserLabelByName(LABEL_NAVN) || GmailApp.createLabel(LABEL_NAVN);

  var søgestreng = SØGEORD + ' -label:' + LABEL_NAVN;
  if (FRA_ADRESSE) søgestreng += ' from:' + FRA_ADRESSE;

  var tråde = GmailApp.search(søgestreng, 0, 10);

  if (tråde.length === 0) {
    Logger.log('Ingen nye salgsrapporter fundet');
    return;
  }

  Logger.log('Fandt ' + tråde.length + ' ny(e) salgsrapport(er)');

  for (var t = 0; t < tråde.length; t++) {
    var beskeder     = tråde[t].getMessages();
    var sidsteBesked = beskeder[beskeder.length - 1];
    var mailKrop     = sidsteBesked.getPlainBody() + ' ' + sidsteBesked.getBody();
    var downloadUrl  = findShopboxLink(mailKrop);

    try {
      if (downloadUrl) {
        Logger.log('Henter fil fra Shopbox: ' + downloadUrl);
        var response = UrlFetchApp.fetch(downloadUrl, { muteHttpExceptions: true });

        if (response.getResponseCode() !== 200) {
          throw new Error('Shopbox svarede ' + response.getResponseCode());
        }

        var filBytes = response.getContent();
        Logger.log('Fil hentet (' + filBytes.length + ' bytes)');

        sendFilTilRailway(filBytes, 'salgsdata.xlsx', sidsteBesked.getDate().toISOString());
        sendDashboard(filBytes, 'salgsdata.xlsx', sidsteBesked.getDate().toISOString());

      } else {
        var vedhæftninger = sidsteBesked.getAttachments();
        var fandt = false;

        for (var v = 0; v < vedhæftninger.length; v++) {
          var fil = vedhæftninger[v];
          if (fil.getName().toLowerCase().indexOf('varesalgsrapport') >= 0 ||
              fil.getName().toLowerCase().indexOf('items sales') >= 0 ||
              fil.getName().toLowerCase().indexOf('.xlsx') >= 0 ||
              fil.getName().toLowerCase().indexOf('.txt') >= 0) {
            Logger.log('Fandt vedhæftning: ' + fil.getName());
            sendFilTilRailway(fil.getBytes(), 'salgsdata.xlsx', sidsteBesked.getDate().toISOString());
            sendDashboard(fil.getBytes(), 'salgsdata.xlsx', sidsteBesked.getDate().toISOString());
            fandt = true;
            break;
          }
        }

        if (!fandt) {
          Logger.log('Hverken Shopbox-link eller vedhæftning fundet i mail: ' + sidsteBesked.getSubject());
          continue;
        }
      }

      tråde[t].addLabel(label);
      tråde[t].moveToArchive();
      Logger.log('✓ Rapport sendt, mail markeret og arkiveret under rapport-sendt');

    } catch(e) {
      Logger.log('✗ Fejl: ' + e.toString());
    }
  }

  ryddGamleRapporter();
}

// ── OPRYDNING: FLYT GAMLE BEHANDLEDE RAPPORTER TIL PAPIRKURV ───────────────────
/**
 * Shopbox sender rapporten meget ofte (hvert par minutter), så de behandlede
 * mails hober sig op. Denne rydder op: beholder de NYESTE BEHOLD_RAPPORTER
 * (så opdaterLøbende stadig har et friskt download-link) og flytter resten til
 * papirkurven. Rører KUN mails med label 'rapport-sendt' = allerede sendt til
 * Railway + dashboard, så der mistes aldrig data. (Papirkurv = 30 dages fortrydelse.)
 */
function ryddGamleRapporter() {
  var tråde = GmailApp.search('label:' + LABEL_NAVN, 0, 200);  // nyeste først
  var antal = 0;
  for (var i = BEHOLD_RAPPORTER; i < tråde.length; i++) {
    tråde[i].moveToTrash();
    antal++;
  }
  Logger.log('Oprydning: ' + antal + ' gamle rapport(er) flyttet til papirkurv (beholdt ' +
             Math.min(BEHOLD_RAPPORTER, tråde.length) + ')');
}

// ── UGENTLIG PERMANENT OPRYDNING (kør hver søndag via trigger) ────────────────
/**
 * Sletter PERMANENT alle behandlede rapport-mails (label 'rapport-sendt'),
 * undtagen de nyeste BEHOLD_RAPPORTER. Tømmer også papirkurven for disse mails.
 * Rører KUN mails med label 'rapport-sendt' — de er allerede sendt til Railway
 * og dashboard, så ingen data går tabt. Kræver Gmail API-tjenesten (se opsætning).
 *
 * Sæt OPRYD_TØR_KØRSEL = false først, når du har set loggen og er tilfreds.
 */
var OPRYD_TØR_KØRSEL = true;

function ugentligOpryddingSøndag() {
  // Aktive (ikke i papirkurv) — nyeste først; de nyeste BEHOLD_RAPPORTER springes over
  var aktive = hentBeskedIds('label:' + LABEL_NAVN + ' -in:trash');
  var slettes = aktive.slice(BEHOLD_RAPPORTER);
  // Allerede i papirkurven — slettes altid
  slettes = slettes.concat(hentBeskedIds('in:trash label:' + LABEL_NAVN));

  Logger.log('Oprydning søndag: ' + aktive.length + ' aktive, ' + slettes.length +
             ' slettes permanent (beholder ' + Math.min(BEHOLD_RAPPORTER, aktive.length) + ')' +
             (OPRYD_TØR_KØRSEL ? ' — TØR KØRSEL, intet slettet' : ''));

  if (OPRYD_TØR_KØRSEL) return;

  for (var i = 0; i < slettes.length; i += 1000) {
    Gmail.Users.Messages.batchDelete({ ids: slettes.slice(i, i + 1000) }, 'me');
  }
  Logger.log('Oprydning søndag: ✓ ' + slettes.length + ' mails slettet permanent');
}

function hentBeskedIds(søgning) {
  var ids = [];
  var token = null;
  do {
    var opts = { q: søgning, maxResults: 500 };
    if (token) opts.pageToken = token;
    var svar = Gmail.Users.Messages.list('me', opts);
    (svar.messages || []).forEach(function(m) { ids.push(m.id); });
    token = svar.nextPageToken;
  } while (token);
  return ids;
}

// ── OPSÆT SØNDAGSTRIGGER (kør én gang manuelt) ────────────────────────────────
function opretSøndagsTrigger() {
  var triggers = ScriptApp.getProjectTriggers();
  for (var i = 0; i < triggers.length; i++) {
    if (triggers[i].getHandlerFunction() === 'ugentligOpryddingSøndag') {
      ScriptApp.deleteTrigger(triggers[i]);
    }
  }
  ScriptApp.newTrigger('ugentligOpryddingSøndag')
    .timeBased()
    .onWeekDay(ScriptApp.WeekDay.SUNDAY)
    .atHour(3)
    .create();
  Logger.log('✓ Trigger oprettet: ugentligOpryddingSøndag kører hver søndag kl. 3');
}

// ── FIND SHOPBOX DOWNLOAD-LINK ────────────────────────────────────────────────
function findShopboxLink(tekst) {
  var mønstre = [
    /https:\/\/api-prod\.shopbox\.com\/api\/v3\/saved-reports\/download-path[^\s"'<>]*/,
    /https:\/\/[^\s"'<>]*shopbox\.com[^\s"'<>]*download[^\s"'<>]*/,
    /https:\/\/[^\s"'<>]*shopbox\.com[^\s"'<>]*\.xlsx[^\s"'<>]*/,
  ];

  for (var i = 0; i < mønstre.length; i++) {
    var match = tekst.match(mønstre[i]);
    if (match) return match[0];
  }

  return null;
}

// ── SEND FIL TIL RAILWAY (bestillingsapp) ─────────────────────────────────────
function sendFilTilRailway(filBytes, filnavn, mailDato) {
  var base64 = Utilities.base64Encode(filBytes);

  var payload = {
    secret:  WEBHOOK_SECRET,
    filnavn: filnavn,
    data:    base64,
    dato:    mailDato
  };

  var options = {
    method:             'POST',
    contentType:        'application/json',
    payload:            JSON.stringify(payload),
    muteHttpExceptions: true,
    headers:            { 'X-Webhook-Secret': WEBHOOK_SECRET }
  };

  var svar       = UrlFetchApp.fetch(RAILWAY_URL, options);
  var statuskode = svar.getResponseCode();
  var svarTekst  = svar.getContentText();

  Logger.log('Railway svar: ' + statuskode + ' - ' + svarTekst);

  if (statuskode !== 200) throw new Error('Railway svarede ' + statuskode + ': ' + svarTekst);

  var json = JSON.parse(svarTekst);
  if (!json.ok) throw new Error(json.error || 'Ukendt fejl fra Railway');
}

// ── SEND FIL TIL DASHBOARD ────────────────────────────────────────────────────
function sendDashboard(filBytes, filnavn, mailDato) {
  var base64 = Utilities.base64Encode(filBytes);

  var payload = {
    secret:  WEBHOOK_SECRET,
    filnavn: filnavn,
    data:    base64,
    dato:    mailDato
  };

  var options = {
    method:             'POST',
    contentType:        'application/json',
    payload:            JSON.stringify(payload),
    muteHttpExceptions: true,
    headers:            { 'X-Webhook-Secret': WEBHOOK_SECRET }
  };

  var svar = UrlFetchApp.fetch(DASHBOARD_URL, options);
  Logger.log('Dashboard svar: ' + svar.getResponseCode() + ' - ' + svar.getContentText());
  // Kaster ikke fejl — bestillingsappen påvirkes ikke af dashboard-fejl
}

// ── LØBENDE OPDATERING (kør hvert 10. min via trigger) ────────────────────────
/**
 * Genbruger download-linket fra den SENESTE Shopbox-mail (inkl. allerede
 * behandlede) og sender filen til dashboardet.
 * Giver tæt-på-live data uden at vente på ny mail fra Shopbox.
 *
 * Sæt trigger: Redaktør → Triggere → opdaterLøbende → Tidsbaseret → Hvert 10. minut
 */
function opdaterLøbende() {
  // Søg i ALLE mails — inkl. arkiverede/behandlede
  var tråde = GmailApp.search(SØGEORD, 0, 5);

  if (tråde.length === 0) {
    Logger.log('opdaterLøbende: Ingen Shopbox-mails fundet');
    return;
  }

  // Find den nyeste besked på tværs af tråde
  var nyesteBesked = null;
  var nyesteDato   = new Date(0);

  for (var t = 0; t < tråde.length; t++) {
    var beskeder = tråde[t].getMessages();
    for (var b = 0; b < beskeder.length; b++) {
      if (beskeder[b].getDate() > nyesteDato) {
        nyesteDato   = beskeder[b].getDate();
        nyesteBesked = beskeder[b];
      }
    }
  }

  if (!nyesteBesked) {
    Logger.log('opdaterLøbende: Ingen besked fundet');
    return;
  }

  var mailKrop    = nyesteBesked.getPlainBody() + ' ' + nyesteBesked.getBody();
  var downloadUrl = findShopboxLink(mailKrop);

  if (!downloadUrl) {
    Logger.log('opdaterLøbende: Ingen Shopbox download-link i mailen fra ' + nyesteDato);
    return;
  }

  Logger.log('opdaterLøbende: Henter fra Shopbox (' + nyesteDato.toLocaleString() + ')');

  try {
    var response = UrlFetchApp.fetch(downloadUrl, { muteHttpExceptions: true });

    if (response.getResponseCode() !== 200) {
      Logger.log('opdaterLøbende: Shopbox svarede ' + response.getResponseCode() + ' — link udløbet?');
      return;
    }

    var filBytes = response.getContent();
    Logger.log('opdaterLøbende: Fil hentet (' + filBytes.length + ' bytes), sender til dashboard...');

    sendDashboard(filBytes, 'salgsdata.xlsx', new Date().toISOString());
    Logger.log('opdaterLøbende: ✓ Dashboard opdateret');

  } catch(e) {
    Logger.log('opdaterLøbende: ✗ Fejl: ' + e.toString());
  }
}

// ── OPSÆT AUTOMATISK TRIGGER (kør én gang manuelt) ────────────────────────────
/**
 * Kør denne funktion ÉN gang manuelt for at oprette den løbende trigger.
 * Den sletter gamle triggere for opdaterLøbende og opretter en ny på 10 min.
 */
function opretLøbendeTrigger() {
  // Slet eksisterende triggere for opdaterLøbende
  var triggers = ScriptApp.getProjectTriggers();
  for (var i = 0; i < triggers.length; i++) {
    if (triggers[i].getHandlerFunction() === 'opdaterLøbende') {
      ScriptApp.deleteTrigger(triggers[i]);
      Logger.log('Slettet gammel trigger for opdaterLøbende');
    }
  }

  // Opret ny trigger: hvert 10. minut
  ScriptApp.newTrigger('opdaterLøbende')
    .timeBased()
    .everyMinutes(10)
    .create();

  Logger.log('✓ Trigger oprettet: opdaterLøbende kører nu hvert 10. minut');
}

// ── TEST FORBINDELSE TIL RAILWAY ──────────────────────────────────────────────
function testForbindelse() {
  var options = {
    method:             'GET',
    muteHttpExceptions: true,
    headers:            { 'X-Webhook-Secret': WEBHOOK_SECRET }
  };
  var svar = UrlFetchApp.fetch(
    'https://bestilling-app-production.up.railway.app/api/rapport-status',
    options
  );
  Logger.log('Bestillingsapp: ' + svar.getResponseCode() + ' - ' + svar.getContentText());

  var svar2 = UrlFetchApp.fetch(
    'https://om-dashboard-production-0f3a.up.railway.app/api/rapport-status',
    options
  );
  Logger.log('Dashboard: ' + svar2.getResponseCode() + ' - ' + svar2.getContentText());
}

// ── TEST MED SENESTE MAIL ─────────────────────────────────────────────────────
function testMedSenesteMail() {
  var tråde = GmailApp.search(SØGEORD, 0, 1);

  if (tråde.length === 0) {
    Logger.log('Ingen mails fundet med søgeord: ' + SØGEORD);
    return;
  }

  var besked = tråde[0].getMessages().slice(-1)[0];
  var krop   = besked.getPlainBody() + ' ' + besked.getBody();
  var link   = findShopboxLink(krop);

  Logger.log('=== TEST RESULTAT ===');
  Logger.log('Emne:           ' + besked.getSubject());
  Logger.log('Dato:           ' + besked.getDate());
  Logger.log('Shopbox link:   ' + (link || 'IKKE FUNDET'));
  Logger.log('Vedhæftninger:  ' + besked.getAttachments().length);

  if (link) {
    Logger.log('→ Henter fil fra Shopbox...');
    var response = UrlFetchApp.fetch(link, { muteHttpExceptions: true });
    if (response.getResponseCode() === 200) {
      var filBytes = response.getContent();
      Logger.log('Fil hentet: ' + filBytes.length + ' bytes');

      try {
        sendFilTilRailway(filBytes, 'salgsdata.xlsx', besked.getDate().toISOString());
        Logger.log('✓ Bestillingsapp OK');
      } catch(e) {
        Logger.log('⚠ Bestillingsapp fejl: ' + e.toString());
      }

      try {
        sendDashboard(filBytes, 'salgsdata.xlsx', besked.getDate().toISOString());
        Logger.log('✓ Dashboard OK');
      } catch(e) {
        Logger.log('⚠ Dashboard fejl: ' + e.toString());
      }
    }
  } else if (besked.getAttachments().length > 0) {
    var vedhæftninger = besked.getAttachments();
    for (var v = 0; v < vedhæftninger.length; v++) {
      var filnavn = vedhæftninger[v].getName().toLowerCase();
      if (filnavn.indexOf('.xlsx') >= 0 || filnavn.indexOf('.txt') >= 0 || filnavn.indexOf('varesalg') >= 0) {
        Logger.log('→ Sender vedhæftning: ' + vedhæftninger[v].getName());
        var fb = vedhæftninger[v].getBytes();

        try {
          sendFilTilRailway(fb, 'salgsdata.xlsx', besked.getDate().toISOString());
          Logger.log('✓ Bestillingsapp OK');
        } catch(e) {
          Logger.log('⚠ Bestillingsapp fejl: ' + e.toString());
        }

        try {
          sendDashboard(fb, 'salgsdata.xlsx', besked.getDate().toISOString());
          Logger.log('✓ Dashboard OK');
        } catch(e) {
          Logger.log('⚠ Dashboard fejl: ' + e.toString());
        }
        break;
      }
    }
  } else {
    Logger.log('→ ADVARSEL: Hverken link eller vedhæftning fundet!');
  }
}
