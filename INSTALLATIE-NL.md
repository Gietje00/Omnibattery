# OmniBattery 3.2 voor Home Assistant

[Voeg Gietje00/Omnibattery toe aan HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=Gietje00&repository=Omnibattery&category=integration) · [Broncode](https://github.com/Gietje00/Omnibattery)

OmniBattery bevat de accuregeling en de optionele onderdelen Energiecentrum, kostenarchief, noodbedrijf en laadplanning. Alle onderdelen zitten in één download. De koppelingen met de echte netmeter, zonnepanelen, prijzen en laadpaal blijven de verantwoordelijkheid van hun eigen integraties.

**Deel alleen de link naar deze gids.** Elke woning gebruikt eigen entiteiten, contractgegevens en apparaatadressen. Houd de Home Assistant-back-up, database, inloggegevens en netwerkgegevens privé.

## Eerste installatie

1. Voeg in HACS de repository `https://github.com/Gietje00/Omnibattery` toe als integratie. Download de versie van **Gietje00**. De oorspronkelijke versie en deze afgeleide versie gebruiken hetzelfde domein. Installeer er één.
2. Herstart Home Assistant. Ga naar **Instellingen → Apparaten & diensten → Integratie toevoegen → Omnibattery**. Stel de hoofdmeter in. Voeg alle accu’s in dezelfde installatie toe. Controleer per apparaat de verbinding, fysieke fase, capaciteit, vermogensgrenzen en laadgrenzen.
3. Maak een volledige back-up van Home Assistant. Open **Omnibattery → Configureren → Energiecentrum en Tools**. Bevestig het toevoegen van de ingebouwde onderdelen. De assistent plaatst verwijzingen naar de meegeleverde YAML-packages in de configuratie. De accuregeling werkt ook zonder deze stap.
4. Controleer de YAML-configuratie in Home Assistant. Herstart na een geslaagde controle. Bij een fout laat je de oude bestanden staan en bekijk je het logboek. Het energiecentrum gebruikt de standaardstructuur met `packages: !include_dir_named packages` onder `homeassistant:`. De assistent maakt die sectie zelf bij een basisconfiguratie. Bij een afwijkende structuur stopt hij ter controle.
5. Open **Energiecentrum en Tools → Accu’s en faseverdeling**. Controleer de voorgestelde totale capaciteit en vervolgens de bronnen voor net, huis, zonnepanelen, voorraad en prijzen. Controleer het teken van de netmeting bij afname én teruglevering. Kijk in **Accu’s en fasen** of alle apparaten online zijn.
6. Stel het contract in volgens de volgende sectie. Bevestig de bronnen en tarieven op het tabblad **Beheer**. Start de installatieassistent en bekijk de actiestatus. Gebruik voor bestaande dashboards eerst **Dashboard en databestanden → Voorstel genereren** en daarna **Bijwerken met back-up**. Eigen dashboards behouden hun aanpassingen. De nieuwe tabbladen worden toegevoegd aan het door OmniBattery beheerde dashboard.

## Grafisch Energiecentrum vanaf 3.2.0

Installeer **ApexCharts Card** van **RomRider** in Marketplace of HACS en vernieuw de browser. De kaart is een apart frontendonderdeel. Controleer bij problemen onder **Instellingen → Dashboards → Bronnen** of de JavaScript-module voor de kaart aanwezig is. Bij de start controleert OmniBattery deze registratie. Zonder kaart verschijnt bij een nieuwe installatie de basisweergave met uitleg. Installeer je de kaart later, dan kun je **Beheer → Dashboard bijwerken** gebruiken.

De weergave bevat 23 grafieken voor de accuplanning, energie, prijzen en kosten en drie voor de proefplanning. De grafieken op **Overzicht**, **Vandaag** en **Morgen** tonen de gewone prognose. Controleer op **Proefplanning** wat de prijsplanner zou doen en hoe extra autolading de prognose beïnvloedt. De grafieken stoppen bij het laatst beschikbare interval. Een onbevestigde Nederlandse uurprijs inclusief btw kan samen met de voorlopige opslag als indicatie worden weergegeven. De terugleverlijn wacht op bevestiging van het contract.

Bestaande, door OmniBattery beheerde basisweergaven krijgen bij de volgende start met de kaart automatisch de grafieken. De oude indeling wordt eerst bewaard in `omnibattery/dashboards/updates`. Via **Beheer → Dashboard herstellen** kun je terug zolang het dashboard daarna niet handmatig is aangepast. Persoonlijke dashboards blijven bij deze overstap ongemoeid. De update schakelt geen regeling in. De gezamenlijke knop op **Overzicht** vraagt om bevestiging.

### Virtuele planning vanaf 3.2.4

Open **Overzicht → Virtuele planning** in het beheerde Energiecentrum. De simulator werkt ook wanneer de echte bediening en prijssturing uitstaan. Er is geen activeringsknop nodig. De simulatie doet geen apparaatopdrachten en wijzigt geen tarief, leerprofiel of kostenregistratie.

- Bij de eerste geldige meting beginnen twee virtuele accu’s op dezelfde gewogen accustand. Daarna houden ze hun eigen voorraad bij. De eerste volgt het dynamische prijsplan. De tweede vangt alleen zonneoverschot en netto huisverbruik op. De echte accustand blijft apart zichtbaar.
- Elke 15 seconden worden beide standen bijgewerkt met het gemeten huisverbruik en de zon. Het wisselstroomvermogen van de echte accu’s corrigeert de P1-meting voor handmatig laden en ontladen. De auto telt mee via het huisverbruik. De simulatie voegt geen voorbeeldrit toe. Een auto die zelden laadt is daardoor lastig te voorspellen.
- De prijsplanner rekent per kwartier met de geldende contractprijs. Een uurprijs blijft vier kwartieren gelijk. De planning wordt elke minuut en bij nieuwe prijzen bijgewerkt. Grafieken tonen de komende 24 uur, de tabellen lopen door tot het einde van de aaneengesloten prijzen en prognose.
- De simulatie gebruikt de gezamenlijke capaciteit, onder- en bovengrens, vermogens, netlimiet en rendement. Individuele fasegrenzen, temperatuurbegrenzing en apparaatafwijkingen kunnen in werkelijkheid een ander resultaat geven. Het verschil in dagkosten houdt geen rekening met de waarde van de resterende voorraad.
- De actuele virtuele stand wordt periodiek lokaal bewaard. Bij een herstart, verouderde gegevens of ontbrekende metingen wordt de onderbreking overgeslagen. De dagtellers beginnen om middernacht opnieuw, de accustanden lopen door. Bij een gewijzigde capaciteit of een stand buiten de nieuwe grenzen pauzeert de simulatie.

### Beveiliging van het verbruiksprofiel vanaf 3.2.3

Bij handmatig laden telt OmniBattery de gemeten uitwisseling van alle thuisaccu’s mee in de energiebalans. Als de netmeter bijvoorbeeld 8.200 W afname meldt en vier accu’s samen 4.000 W laden, blijft 4.200 W voor het huis inclusief een auto op dezelfde meter. Dat geldt zolang de auto geen aparte verbruiksuitsluiting heeft.

Bij een ontbrekende netmeting, een onbereikbare accu of een ontbrekende of verouderde vermogensmeting onderbreekt OmniBattery het leren. Voor de netmeter en de vermogensmetingen geldt een maximale leeftijd van 65 seconden. Een nieuwe SOC-waarde ververst geen oude vermogensmeting. Na herstel begint het meten opnieuw zonder het gat op te vullen.

**Diagnostiek → Beveiliging verbruiksprofiel** toont de meetstatus, het aantal overgeslagen kwartieren en de laatste reden. De voorspelling sluit het hele betrokken kwartier uit, ook na herstart en aanvulling uit Recorder. Geldige andere kwartieren blijven bruikbaar. De terugvalberekening gebruikt een getroffen dag niet als volledig dagtotaal of als correctie op het verbruik voor de rest van de dag.

De uitsluitingen blijven bij het profiel van vandaag en de 28 voorgaande dagen. Eerdere meetgaten worden niet achteraf beoordeeld. De oorspronkelijke meetgeschiedenis en kostenregistratie blijven intact. De beveiliging geeft geen opdrachten aan accu’s of laadpaal.

### Prognose en compacte indeling vanaf 3.2.2

**Morgen** toont de verwachte zonneproductie en het einde van de prognose. Met complete kwartierblokken voor morgen kan het Energiecentrum de hele dag tonen, ook wanneer voorspellend laden uit staat. Bij onvoldoende prijsgegevens blijft het bestaande bereik van ten minste twaalf uur gelden voor de basisprognose. Als de planner zelf geen prognose levert, blijven de betreffende delen leeg. Controleer bij **Sensoren** de resterende zonneprognose en de aan het energiedashboard gekoppelde dakvlakken. Selecteer elk dakvlak één keer.

Kies onder **Energiecentrum en Tools → Dashboard** de actie **Proefplanning verwijderen met back-up** om de proefpagina, verwijzingen en de keuzelijst voor extra autolading uit het beheerde dashboard te halen. Via **Dashboard herstellen** kun je de vorige indeling terugzetten. Je kunt accuregeling en voorspellend laden apart inschakelen.

Een laadpaal achter de hoofdmeter telt bij normaal gebruik mee in het geleerde huisverbruik, zolang die belasting niet is uitgesloten. Een herhaald nachtelijk laadpatroon kan de raming beïnvloeden. Zonder een aparte meting weet het systeem niet wanneer de auto ingeplugd is. Tel hetzelfde verbruik niet nog eens als extra lading mee.

## Proefplanning en gezamenlijke bediening vanaf 3.1.0

Open **Energiecentrum → Proefplanning**. De kolommen tonen de berekende eindstand per uur en per kwartier. De eerste kolom volgt het huishoudelijk verbruik. De tweede speelt dezelfde prognose door met de prijsplanner. Er worden geen afspraken of opdrachten naar de actieve regeling geschreven. Controleer de vermogens en het rendement van de virtuele accu onder Instellingen. De proef behandelt de accu’s als één geheel en berekent geen exacte fasestromen.

Bij een onbevestigd contract is alleen de Nederlandse bron met uurprijzen inclusief btw en een ingevulde opslag bruikbaar voor deze prijsproef. Bij ontbrekende prijskwartieren blijft de P1-proef beschikbaar. Bevestig het echte contract apart in Beheer en configureer de inkoop- en terugleverbron voor de echte prijsregeling.

Met een ingesteld autovenster kun je extra verbruik kiezen. Het voorbeeld verdeelt de energie over het goedkoopste aaneengesloten blok van minimaal twee uur binnen dit venster. Een gekoppelde groep, laadverliezen of het werkelijke vermogen kunnen de tijd veranderen. Lokale load balancing blijft nodig. Na een herstart vervalt de keuze.

Open **Accu’s en fasen → OmniBattery aan voor alle accu’s** om de bediening bewust over te nemen. Dit kan direct het vermogen wijzigen. De gezamenlijke schakelaar gebruikt alleen de RS485-accu’s van één volledige installatie en staat los van prijssturing en de auto. Bij een gemengde stand moet je eerst de bediening gezamenlijk uitzetten. Bij een onbevestigde vrijgave controleer je de verbinding en de Marstek-app. Probeer daarna opnieuw gezamenlijk uit te schakelen. De knop wordt pas volledig actief weergegeven bij bevestigde terugmelding van alle apparaten.

## Een nieuwe Marstek koppelen vanaf 3.0.1

Een nieuwe Marstek start met alleen uitlezen. Tijdens installatie, herstart, opnieuw verbinden en afsluiten laat OmniBattery de apparaatinstellingen ongemoeid. Eerder gekoppelde accu’s behouden hun opgeslagen keuze.

1. Controleer het actuele netvermogen, de fasemetingen in ampère, de fysieke fase en de vermogens- en laadgrenzen per accu. Controleer ook de ingestelde regeling in de Marstek-app. Zorg dat er geen andere externe regelaar tegelijk opdrachten verstuurt.
2. Open **OmniBattery Energiecentrum → Accu’s en fasen** voor de gezamenlijke bediening. De losse schakelaars blijven beschikbaar voor diagnose. Open via **Instellingen → Apparaten en diensten → Omnibattery** de betreffende accu en kies **RS485-besturingsmodus**. De naam geldt ook bij een netwerkkabel.
3. Zolang de schakelaar uit staat, leest OmniBattery alleen mee. Zet de schakelaar pas aan wanneer die accu door OmniBattery mag worden geregeld. Bij inschakelen controleert de integratie de metingen en vraagt de accu om bevestiging. Daarna worden de ingestelde limieten toegepast. Controleer de terugmelding en het werkelijke vermogen per accu.
4. Met **Uit** geeft OmniBattery de besturing vrij. Controleer de gekozen modus in de Marstek-app. Bij een onbevestigde vrijgave blijft OmniBattery geblokkeerd en kan de schakelaar een onbekende status tonen. Controleer in dat geval de verbinding en de accu zelf. De algemene handmatige modus pauzeert de automatische regeling en heeft een andere functie.

## Overstappen van de losse OmniBattery Tools

1. Maak een volledige Home Assistant-back-up en bewaar die buiten het systeem. Maak ook via de oude Tools een archiefback-up. Wacht tot lopende onderhoudstaken klaar zijn. Laat de losse integratie en alle gegevens staan.
2. Werk de bestaande OmniBattery-installatie bij naar 3.0 en herstart Home Assistant. Open **Omnibattery → Configureren → Energiecentrum en Tools**. Controleer dat de oude Tools worden herkend en bevestig de overstap.
3. De assistent controleert de standaardpackages. Hij bewaart de gewijzigde bestanden en een gecontroleerde kopie van de gevonden SQLite-database onder `/config/omnibattery/migration_backups/tools-…`. De oorspronkelijke database blijft op haar eigen plek. De oude beheerintegratie wordt uitgeschakeld. Bij een oudere versie kan het logboek melden dat de afsluiting nog een herstart vraagt.
4. Controleer de YAML en herstart Home Assistant. Bij het starten koppelt OmniBattery de oude archief- en beheerentiteiten aan dezelfde configuratie als de accu’s. De bestaande entiteits-ID’s, unieke ID’s, tarieven, instellingen en historische opslag worden hergebruikt. Voor overgenomen installaties blijven de oude servicenamen als alias beschikbaar. De losse integratie blijft uitgeschakeld.
5. Controleer de vroegste en laatste meting, kosten van vorige week, accustatus, noodinstellingen, dashboard en entiteitsnamen. Controleer ook dat je geen entiteiten met een extra `_2` ziet. Laat de oude Tools uitgeschakeld tot de controle is afgerond. Verwijder geen oude database, helpers of dashboard.
6. Als de controle mislukt, laat de oude en de nieuwe archiefschrijver nooit tegelijk draaien. Gebruik de volledige back-up voor herstel van code, packages, register en oude instellingen als één geheel.

Bij eigen YAML, dubbele archiefmappen of afwijkende koppelingen kan de assistent stoppen. Controleer dan eerst de configuratie. Een kopie van de oude regel `- platform: omni_energy_archive` buiten de herkende packages kan een tweede registratie veroorzaken. De ingebouwde versie laadt het archief via dezelfde configuratie als de accu’s. De assistent laat onbekend maatwerk ongemoeid.

## Contract en zonnepanelen

- Kies **Energiecentrum en Tools → Contractprofielen**. Maak per leverancier of contractperiode een eigen profiel. Gebruik de bedragen op het actuele contract. Bij een overstap kies je een ander profiel, controleer je de velden en bevestig je de activering. De laatst gekozen tarieven gaan meteen in.
- De onafhankelijke bron moet bedragen in €/kWh leveren met `raw_today` en later `raw_tomorrow`. Per kwartier zijn `start`, `end` en `value` nodig. Gebruik tijdstippen met tijdzone. Een bron met uitsluitend de prijs van dit moment volstaat niet voor de nachtplanning. Kies als invoer nooit de twee uitgaande OmniBattery-prijssensoren.
- De berekening voor inkoop is bronprijs + opslag. Teruglevering is bronprijs / factor − aftrek. Controleer welke belastingen en toeslagen al in de bronprijs zitten. Gebruik dit profiel alleen als beide formules aansluiten bij het contract. Een leveranciersnaam haalt geen contractgegevens op. De vaste referentietarieven voor de kostenvergelijking stel je apart in.
- Schakel **Terugleververgoeding minimaal € 0/kWh** alleen in als dat in je contract staat. De grens geldt na deling en aftrek, ook in de grafiek bij gebruik van de reservebron. De inkoopprijs kan negatief blijven. Bij oudere profielen staat de grens standaard uit.
- Selecteer bij de dynamische prijsinstellingen van OmniBattery `sensor.omnibattery_inkoopprijs` en `sensor.omnibattery_terugleverprijs`. Vergelijk meerdere kwartieren met de leveranciersapp. Controleer bij een wissel ook de eerstvolgende geplande laadblokken. De auto kan dezelfde inkoopcurve gebruiken.
- Koppel een actuele PV-productiemeter en zo mogelijk een prognose. De optionele schatting via Open-Meteo gebruikt na activering de ingestelde locatie en het ingevoerde piekvermogen. Controleer de opbrengst op bewolkte én zonnige dagen.

### Nederlandse beursprijzen via de ingebouwde Nord Pool-integratie

1. Stel Nord Pool in voor Nederland en EUR. Controleer de huidige prijs en de tijdzone Europe/Amsterdam. Download [het optionele package voor Nederland](examples/omnibattery_nordpool_nl.yaml) en controleer de entiteitsnaam bij `bron`.
2. Plaats het bestand als nieuw bestand in `/config/packages/` bij de hierboven beschreven package-indeling. Controleer de configuratie en herlaad de sjabloonentiteiten. Controleer dat `sensor.omnibattery_nord_pool_nl` dezelfde actuele beursprijs toont als Nord Pool.
3. Kies onder **Beheer** de bron die bij het contract past. `sensor.omnibattery_nord_pool_nl` bevat kale beursprijzen in EUR/kWh. `sensor.omnibattery_nl_uurprijs_incl_btw` neemt per uur het gemiddelde van de vier kwartieren en rekent daar 21% btw over. Alle vier de kwartieren binnen dat uur krijgen dezelfde prijs. Beide sensoren werken met volledige dagen van 92, 96 of 100 kwartieren. Vanaf 13 uur wordt ook de volgende dag opgevraagd.
4. Laat de contractbevestiging uit tot de prijsperiode, belasting, btw, opslag en terugleververgoeding zijn gecontroleerd. Voor een inkoopprijs inclusief btw en een terugleververgoeding gelijk aan de kale uurprijs kies je de uurbron, de som van inkoopvergoeding en energiebelasting inclusief btw als opslag, factor 1,21 en aftrek 0. Vergelijk met de leveranciersapp. Reken een eventuele bonus die alleen bij rechtstreekse teruglevering van zonnepanelen geldt nooit mee als opbrengst voor de accu.

## Meerdere accu’s op drie fasen

Bij vier accu’s van elk 5,12 kWh is de nominale capaciteit samen 20,48 kWh. De werkelijk bruikbare energie hangt af van laadgrenzen en verliezen. Controleer de waarde per apparaat.

| Onderdeel | Wat je controleert |
| --- | --- |
| Marstek Venus E 3.0 | Geef elke accu een unieke naam. Gebruik het lokale adres en de werkelijke Modbus TCP-instellingen van het apparaat. Controleer dat geen tweede regelaar tegelijk opdrachten verstuurt. |
| Aansluiting van 3 × 25 A | Controleer per fase de juiste stroomsensor en de ingestelde grens met de installateur. Controleer ook de afzonderlijke groepen en vermogenslimieten. De software kent de bedrading niet. |
| Twee accu’s op L1 | Wijs beide expliciet aan L1 toe. Controleer de fasen van de andere twee accu’s. De regelaar verdeelt de beschikbare ruimte over alle accu’s van dezelfde fase. |
| HomeWizard P1 | Gebruik het nettovermogen als primaire meting. De fasebeveiliging verwacht actuele, getekende stromen in A of mA. Afname is positief, teruglevering negatief. Controleer of de gekozen P1-sensoren richting weergeven. |
| Marstek CT002 | Alleen te koppelen wanneer in Home Assistant een onafhankelijke, lokale en actuele meting van het totale nettovermogen beschikbaar is. Laat de tweede meting anders uit. Een afgeleide kopie van P1 is ongeschikt. |

Kies bij **Tweede netmeter** eerst `compare`. Controleer de metingen bij wisselende belasting. Voor `fallback` moet de gebruiker de plaats en richting bevestigen. De software vereist minstens zes verschillende meetparen over minstens 25 seconden, voldoende verandering in het vermogen en maximaal vier seconden verschil tussen de twee tijdstempels. Drie afwijkende paren geven een waarschuwing.

Bij uitval mag een vooraf gecontroleerde reservemeter tijdelijk overnemen, maximaal tien minuten sinds de laatste goede vergelijking. Als de gekozen meting ouder is dan 15 seconden, pauzeren in deze modus de automatische accuopdrachten. De reservemeter vervangt geen ontbrekende fasemetingen.

## Ratio Smart Solar en nachtelijk laden

1. Koppel de laadpaal via de aparte [Ratio-koppeling voor Home Assistant](https://github.com/aaearon/home-assistant-ratio). Controleer eerst of deze laadpaal de kabelstatus, het actuele laadvermogen in W en de schakelaar voor de laadsessie aanbiedt. De integratie gebruikt de Ratio-cloud. Houd de lokale load balancing aan. De CT002 en een Home Assistant-automatisering vervangen de lokale beveiliging van de laadpaal niet.
2. Open **Omnibattery → Configureren → Auto en nachtplanning**. Begin met `shadow`. De planner toont laadblokken en verstuurt geen commando’s naar de laadpaal. Bij één herkende Ratio stelt de wizard de drie bijbehorende entiteiten voor.
3. Meet op welke fasen de auto werkelijk laadt. Vul de juiste fasen en de maximale laadstroom per fase in. Deze waarden dienen voor de vermogensberekening. OmniBattery wijzigt geen stroomlimiet, laadmodus of beveiliging in de laadpaal. Controleer ook de ingestelde maximale totale netafname in OmniBattery.
4. Stel de gewenste hoeveelheid kWh aan de laadpaal per aansluiting, de begintijd en het vertrekuur in. De planner kent het actuele accupercentage van de auto niet. Een laadvenster van 22.00 tot 07.00 uur is een voorbeeld. Het doel geldt per keer dat de kabel is aangesloten.
5. Kies `car` om de goedkoopste bekende kwartieren voor de auto mee te nemen in de netruimte voor de accuplanning. Bij `battery` vermijdt de auto zo mogelijk de al geplande netlaadblokken van de thuisaccu’s. Het systeem rekent opnieuw bij nieuwe prijzen, een veranderde kabelstatus en gemeten verbruik. Laden voor het venster bij overschot en laden bij tijdnood zonder bekende tarieven zijn aparte keuzes.
6. Bekijk **Auto** op het beheerde dashboard. Controleer de actuele vermogens, het vertrekuur, het verwachte tekort en de raming tegen inkooptarief. Het geschatte voordeel vergelijkt met zo vroeg mogelijk laden binnen het ingestelde venster. Een meetgat of ontbrekende prijs maakt de kosten onzeker.
7. Test met toezicht. Zet pas daarna `auto` aan en bevestig dat OmniBattery de enige tijdplanner voor de lader is. In deze modus kan ook een elders gestarte sessie buiten het laadvenster worden gestopt. Een bestaande tegenstrijdige verbruiksuitsluiting blokkeert activering. Bij een ontbrekende koppeling blijf je in `shadow` of gebruik je `off`.

De P1 kan het laadvermogen eerder meten dan de Ratio-cloud. Na een startopdracht wacht OmniBattery maximaal 130 seconden op bevestiging door de vermogensmeting van de laadpaal. Bij uitblijven van die bevestiging vraagt het systeem om te stoppen. De controle op actuele net- en fasegrenzen blijft tijdens het wachten actief.

De regeling vraagt via de sessieschakelaar om starten en stoppen. Slechte verbindingen, laadverliezen of te weinig netruimte kunnen het doel onhaalbaar maken. Controleer de laadpaal zelf bij verbindingsverlies. Een cloudopdracht garandeert geen fysieke stop. De software is geen vervanging voor zekeringen, lokale beveiligingen of controle door een installateur.
