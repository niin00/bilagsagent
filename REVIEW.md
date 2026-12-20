# Gjennomgang av etappe 1

Denne kopien beholder det opprinnelige datasettet, alle de 77 testene og samme databaseskjema. Endringene gjelder den lokale SQLite-løsningen. De 14 nye testtilfellene ligger i `tests/test_review.py`. Tillegget etter kryssjekk (se nederst) gir én ekstra test i `tests/test_bilagsagent.py`. Totalt: 77 + 14 + 1 = 92 tester.

## Hva vi kunne gjenskape i originalen

| Hendelse | Resultat i originalen | Endring i denne kopien |
| --- | --- | --- |
| B24 gikk til manuell behandling. Konteringen ble tilpasset oppgitt total på 1 537,50 kr, mens fakturalinjene bare summerte til 1 437,50 kr. | Godkjenningen bokførte bilaget. | Godkjenningen kontrollerer summen på originalfakturaen på nytt. En rettet kontering alene løser ikke avviket. |
| B29 gikk fra manuell dublettsak til forslag med samme leverandør og fakturanummer som et ventende forslag. | Den nye saken kunne bokføres mens den gamle ventet. | Eldste ventende forslag har prioritet, målt etter utkast-ID. Et manuelt dublettvarsel blokkerer ikke originalen. |
| En annen forbindelse lagret versjon 2 etter at godkjenningen hadde lest versjon 1, før selve bokføringen. | Versjon 1 ble bokført mens versjon 2 sto som gjeldende i en godkjent sak. | Skriveoperasjoner starter med `BEGIN IMMEDIATE` før tilstanden leses. En samtidig rettelse må vente eller prøve igjen. |
| Et godkjenningsforsøk ble avvist, og et annet oppslag returnerte hele kontoplanen. | Avvisningen manglet i loggen. Svaret fra kontoplanen ble kuttet etter 4 000 tegn og kunne ikke leses som JSON. | Mislykkede beslutninger logges etter tilbakerulling. Hele resultatet lagres som JSON for syntetiske data. |

Koden sjekker også leverandør, fakturanummer, total, konteringslinjer og gyldige kontoer på nytt ved godkjenning. Den behandler nullverdier som manglende obligatoriske felt. Avvisning krever navn og begrunnelse.

## Slik etterprøver du funnene

Følg installasjonen i README i et nytt virtuelt miljø. Kjør deretter følgende fra prosjektmappen.

```bash
python -m pytest -q
python -m pytest tests/test_review.py -q
ruff check .
```

De nye testene bruker midlertidige databaser. Samtidighet testes både med to tråder og ved å starte en rettelse via en annen forbindelse akkurat før bokføringen. En simulert feil etter innsetting av bilagslinjer skal rulle tilbake hele den lokale operasjonen. En egen test starter en MCP-server over stdio, henter 50 fakturaer og lager ett forslag. Testet med Python 3.12.16 og MCP 2.4.0.

## Før neste etappe

- Gi agenten tilgang til de åtte verktøyene. Hold kildekode, filsystem og fasit utenfor agentens tilgang. Fasit finnes både i seed.py og i data/ground_truth.json. Ved testen med MCP 2.4.0 kom JSON i tekstinnholdet. Klienttesten håndterer også strukturerte svar.
- Bruk en ny kopi av samme startdatabase for hver uavhengige evaluering. Mål agentens første valg og hvilke feil serveren stoppet hver for seg. Evalueringen bør kontrollere flagget på B25 selv om forslaget ellers er korrekt.
- Leverandør, fakturanummer og total sammenlignes mot utkastet. Det finnes fortsatt ingen låst kopi av hele kildedokumentet. Versjonsnummeret gjelder konteringsforslaget. Før en integrasjon tillater endring av kildedokumentet, bør hver versjon bindes til et uforanderlig dokument.
- Hver operasjon skal ha en egen ledig SQLite-tilkobling. Suksessloggen og lokale endringer lagres i samme transaksjon. Loggen kan mangle ved utilgjengelig database eller avvisning før et kall når applikasjonen. Lesing via approval.view logges ikke. Navn er oppgitt av klienten og er ikke autentisert. Bruk bare syntetiske data.
- SQLite kan ikke angre en ekstern bokføring. Tripletex krever separat håndtering av avbrudd, usikker status og gjentatte forespørsler. Konto, mva-behandling og faglig fasit er ikke kvalitetssikret av regnskapsfører i denne gjennomgangen.

## Tillegg etter kryssjekk

De 14 nye testene ble kjørt mot den forrige versjonen. 13 feilet. 12 av dem skyldtes reelle svakheter. Den siste, stdio-testen, feilet bare fordi mappeoppsettet var et annet.

Ett funn manglet i gjennomgangen: Det forhåndsutfylte utkastet for HF-55077 hadde ingen kildefaktura og kunne derfor aldri godkjennes. Med regelen om at det eldste forslaget har prioritet, ville det blokkert alle senere forslag for samme faktura til noen avviste det. Nå har utkastet en egen kildefaktura (Q01) i innboksen. Q01 er ikke med i evalueringssettet. En ny test viser at utkastet kan godkjennes, og at kopien (B29) deretter blir stoppet som allerede bokført.
