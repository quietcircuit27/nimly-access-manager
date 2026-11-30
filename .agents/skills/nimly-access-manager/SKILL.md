---
name: nimly-access-manager
description: Använd vid arbete i Home Assistant-integrationen Nimly Access Manager med upptäckt av Nimly-lås via Zigbee2MQTT, användarplatser för PIN, RFID och fingeravtryck, eller händelselogg och upplåsningsnotiser per person.
---

# Nimly Access Manager

## Hitta och lägga till lås

Utgå från `devices.py` och `config_flow.py` i `custom_components/nimly_access_manager/`. Läs Zigbee2MQTT:s enhetslista på `<base_topic>/bridge/devices`. Det sparade MQTT-meddelandet kan komma direkt vid prenumeration. Enhetslistan visar vilka lås som går att lägga till. Upplåsningar kommer på låsets eget ämne.

Visa aktiverade, stödda Nimly-enheter som exponerar typen `lock`. Användaren väljer **Nimly Access → Lägg till lås** och växlar sedan dörr med **Lås**. Identifiera dörren med basämne och IEEE-adress. Följ ändringar av `friendly_name` för visning och prenumeration. Om namnet återanvänds av ett annat lås ska den ursprungliga dörrens kommandon och händelser fortfarande höra till rätt IEEE-adress.

Håll profiler, användarplatser, historik och notisinställningar knutna till dörrens konfigurationspost. Vid uppgradering ska Huvudentré behålla sin post och sitt historiska händelse-ID `huvudentre`. Huvudentré är projektets Code Pro-testlås. Groventré används dagligen på Nimly Connects separata nät och ska förbli parad där. Stäm av modellstödet innan du ändrar åtkomstfunktioner. För Nimly Code visar integrationen låsstatus och rapporterade upplåsningar. Åtkomsthanteringen gäller Code Pro.

## Tilldela användarplats före registrering

För RFID och fingeravtryck är appen källa för vem som tilldelats vilken plats på vilket lås. Reservera platsen för profilen och metoden innan guiden visas. Om en plats visar sig vara upptagen vid dörren, markera den som upptagen och tilldela en ny. Återanvänd en pågående reservation när användaren öppnar guiden igen.

Visa platsnumret i guiden för fysisk registrering. När användaren markerar sig klar börjar ett verifieringsfönster på 120 sekunder. Bekräfta först när en ny upplåsning matchar dörr, metod och reserverad plats. Se `enrollment.py`.

PIN kan provisioneras från appen. Fjärradering av RFID har verifierats fysiskt på Huvudentré. Fjärrstart av RFID-inlärning via Zigbee är fortfarande obekräftad. Ett lyckat svar på `setRfidCode` räcker inte för att markera en bricka som fungerande. Tillverkarens `0x47` beskriver länken från Zigbee-modulen till ATmega. Attribut `0x0102` har okänd betydelse.

## Visa vem som låste upp

Använd de aktuella fälten `action`, `action_source_name` och `action_user`. Förkasta återspelade MQTT-meddelanden och dubbletter. Äldre `last_*`-värden kan följa med en ny statusrapport. Koppla personen via bekräftat ägarskap för rätt dörr, metod och plats. Visa **Okänd användare** vid osäker träff.

Loggen rymmer de senaste 200 upplåsningarna per dörr. Spara profilnamnet som gällde då och visa mottagningstiden i Home Assistants tidszon. Håll loggen infälld från början och bevara användarens val vid filtrering och paneluppdatering. Utelämna PIN-värden, råa MQTT-meddelanden och biometriska uppgifter ur historik och notiser. **Ändra notis** styr mottagaren per profil. Automationen ska bara avisera vid en identifierad upplåsning för den valda dörren och profilen.

## Verifiera ändringar

Kör `python3 -m unittest discover -s tests` och `node --test tests/test_unlock_panel.cjs` från projektroten. Täck särskilt två lås med samma platsnummer, byte av MQTT-namn och bibehållen historik efter uppgradering. Kontrollera Git och `manifest.json` före besked om vilken version som finns att installera via HACS.
