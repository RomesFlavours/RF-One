# MyRF — Audit dei percorsi di raccolta informazioni
**Data:** 27 dicembre 2026 (America/New_York)  
**Ambiente:** RF-One produzione + RF1W staging  
**Tipo:** verifica non distruttiva; nessuna sincronizzazione forzata, nessuna modifica a dati operativi

## Verdetto

RF Management è **pubblicato**: App Runner `rfone-web` RUNNING sull'immagine
`rfone-web:myrf-management-main-20261227-r4`; PR
[#109](https://github.com/RomesFlavours/RF-One/pull/109) merged in `main`.
RF1W staging RUNNING su `rfone-staging-foundation-web:myrf-management-main-20261227-r4`.
La sincronizzazione schema/database in produzione è documentata dal task ECS
`rfone-myrf-main-sync` concluso con exit code 0 e
`REAL_DB_MAIN_SYNC_SMOKE_PASS`. HTTP non autenticato e log di avvio verificati.
La produzione usa `RFONE_MYRF_RELEASE_MODE=operational`.

**Non equivale ad avere una raccolta automatica da tutti i Domain.**
Le sorgenti dirette di attività personali collegate a MyRF sono
**Management, Projects e Training**. Registry/Organization forniscono
l'identità e l'autorità. La rete di **Attention Management** ha produttori
applicativi accertati in **Management** (task bloccati) e **Tips**
(problemi sulle istruzioni di pagamento e persistente Payment Readiness
NOT READY). Altri Domain sono oggi principalmente collegamenti o dati
consultabili senza un produttore di incarichi MyRF verificato.

## La regola dei livelli

- **L0 — Catalogato:** Domain descritto nel software, ma non necessariamente pubblicato.
- **L1 — Navigazione:** URL reale, app disponibile e autenticazione/autorizzazione.
- **L2 — Raccolta:** adattatore MyRF legge record originali per l'utente
  identificato tramite Registry, senza inventare work items.
- **L3 — Evento:** il modulo emette Attention/una vera attività con source
  reference, ownership e stato, instradandola tramite Organization.
- **L4 — Ciclo completo:** assegnazione, appuntamento di esecuzione, prova di
  completamento nel modulo originale, verifica indipendente e briefing
  aggiornato collaudati su un evento reale.

**L1 non autorizza a dichiarare L2/L3/L4 raggiunti.**

## Matrice di produzione

| Componente | Destinazione / risorsa | Raccolta reale in MyRF | Giudizio e differenza da colmare |
|---|---|---|---|
| Registry / Employees | `/administration/employees` | Identità univoca tramite `context_person_id`, domain permission | **Supporto L2**. Non è di per sé un generatore di task |
| Organization | `/admin/organization` | Gerarchia, responsabilità, ownership e routing Attention | **Supporto L3**. Instradamento attivato dai moduli produttori, non automaticamente da un link |
| RF Management | `/management/personal`, `/management/control` | `ManagementActivity`, routine, stati, verifiche, Decision Log; blocco → Attention | **L2 + L3**. Il ciclo funzionale core è rilasciato; verificare ogni eventuale produttore esterno separatamente |
| Project Management | `/projects` | `ProjectTask` incompleti dell'assegnatario confermato | **L2**. Non genera da solo eccezioni di Bank/Kitchen/Purchasing |
| Training | `/training` | `TrainingAssignment` via RF-One↔Training identity e autorizzazione Training | **L2**. Gli altri moduli devono richiedere i corsi usando il flusso competente |
| Tips | `/tips` (servizio separato) | Attention per pagamento Tips in `NEEDS_ATTENTION` e readiness ripetutamente fallita | **L3 parziale**: non tutti gli eventi Tips sono automaticamente task |
| Compensation | `/compensation` | Collegamento e funzioni payroll | **L1**; collegare approvazioni e anomalie tramite evento autorevole |
| Selection | `/selection` (CloudFront → servizio dedicato) | Collegamento alle candidature, colloqui, selezione | **L1**; presa in carico di candidature/interviste non ancora feed MyRF completo |
| Bank | `/bank` / applicazione dedicata | Consultazione e riconciliazione | **L1**; WHO/WHY non risolti, riconciliazione e verifiche economiche non sono ancora produttori Attention verificati |
| Purchasing / Receiving | **Non disponibile su `/purchasing` produzione (HTTP 404)**; servizio staging separato | Nessuna integrazione produzione accertata | **Staging soltanto**; PO, Receiving, Invoice e Bank devono restare proprietari dei rispettivi movimenti |
| Inventory | Non un Domain operativo autonomo verificato nella home produzione | Nessuna | **Da integrare** quando esiste l'evento fisico reale su PO/Receiving/giacenze |
| Kitchen | `/kitchen` e servizi Kitchen separati | Consultazione ricette/preparazioni | **L1**; ritardi/pass/Help non alimentano ancora automaticamente MyRF |
| Kitchen Board / Kitchen Call | Servizi App Runner separati | Flussi di cucina/chiamata operativi fuori dal task feed MyRF | **L1 separato**, non L3; servono eventi correlati e instradati |
| POS / Clover | `/restaurant/pos` | Prototipo ordine e connettore | **L1**; nessun producer MyRF accertato per ticket/ordini bloccati |
| Clover Acquisition | `/clover-acquisition` | Operazione sincronizzazione / backfill | **L1**; fallimenti di sincronizzazione non sono un feed completo Attention |
| Wines | `/restaurant/wines` | Catalogo e listini | **L1 informativo**, non task |
| Development Journal | `/dev-journal` | Evidenze di sviluppo | **L1**. Non genera automaticamente incarichi operativi |
| Control Center | `/admin/control-center`, Owner only | Stato dei componenti e release | **Controllo Owner**, non un sostituto di Project Management |

Il codice ufficiale in `main` contiene 14 Domain registrati:
`KITCHEN`, `EMPLOYEES`, `TRAINING`, `TIPS`, `COMPENSATION`,
`SELECTION`, `BANK`, `CLOVER_ACQUISITION`, `WINES`, `POS`,
`MANAGEMENT`, `PROJECTS`, `ORGANIZATION`, `DEV_JOURNAL`.
Control Center è una funzione Owner separata. Purchasing è nell'ambiente
staging e non va considerato già rilasciato sul dominio pubblico.

## Percorso effettivo dei dati oggi

1. Utente autenticato → `RFOneAccount` → `employee_directory.context_person_id`.
2. Registry e Organization definiscono responsabilità e limiti degli
   accessi; la sola presenza del link non è un'autorizzazione.
3. `myrf_schedule_panel.canonical_items` seleziona soltanto attività
   Management, task Projects e corsi Training effettivamente assegnati.
4. `attach_schedule` legge la data `scheduled_date` del record originale.
5. MyRF Home e Daily Brief mostrano la vista giornaliera con date di
   esecuzione distinte dalle scadenze.
6. L'esecuzione/completamento rimane nel modulo proprietario.
7. `management_service.personal_attention` utilizza
   `attention_service.list_attention_for_identity` per gli eventi
   instradati; Management Control gestisce i blocchi e la verifica.
8. I moduli senza produttore non diventano attività per magia.

**Nota sulla policy di Projects:** nel codice della release corrente, il
dipendente con `MANAGEMENT.personal` può visualizzare il proprio task
Projects assegnato anche senza il grant dell'intero Domain PROJECTS;
il link lo porta alla sezione personale Management anziché aprirgli
l'intero modulo Projects. Questo è un percorso di autorizzazione
per singola attività: va trattato in modo esplicito, non scambiato per
un'autorizzazione generale su tutti i progetti.

## Verifiche HTTP e di produzione

- Servizio `rfone-web`: RUNNING; update App Runner SUCCEEDED
  il 27 dicembre, **16:40:52 UTC**.
- Staging `rfone-staging-world`: RUNNING; release parallela r4.
- Produzione: accesso sul dominio ufficiale `https://rfone.romesflavours.com`.
  Richieste GET non autenticate a Management, My Schedule,
  Projects, Training, Selection, Compensation, Bank, Kitchen, POS,
  Wines, Tips, Clover Acquisition, Registry, Organization, Journal
  e Control Center producono redirect di login/servizio, senza
  risposte HTTP 5xx nei controlli eseguiti.
- `/purchasing` restituisce HTTP **404** in produzione;
  `/health` anche 404, ma App Runner produzione verifica il **TCP**:
  questo non equivale a un guasto del servizio.
- In staging `/kitchen` restituisce 404 e `/tips` 403 nel test
  non autenticato. La configurazione UAT non è identica alla produzione.
- Training, Selection, Tips, Kitchen, Kitchen Board, Kitchen Call,
  Bank e Purchasing staging rispondono ciascuno come servizi AWS
  separati (redirect di accesso, senza 5xx osservati).
- Log avvio applicazione produzione sulla nuova istanza: Gunicorn avviato,
  nessun Traceback applicativo nei log campionati.
- ECS `rfone-myrf-main-sync` finale: exit code 0,
  `REAL_DB_MAIN_SYNC_SMOKE_PASS`. I test di rilascio #109 riportano
  bootstrap migrazioni PostgreSQL e 101 verifiche HTTP/concorrenza.
- Il test HTTP non autenticato **non prova** il ciclo con record reali
  né i permessi di ogni account in produzione.

## Percorsi da completare (senza inventare incarichi)

| Priorità | Fonte | Trigger concreto da sviluppare e collaudare | Contratto destinatario |
|---|---|---|---|
| P1 | Bank | Transazione con WHO/WHY irrisolto, pagamento discrepante, verifica necessaria | Attention o task Management autorizzato, con reference al movimento e ambito finanziario |
| P1 | Purchasing / Receiving | PO con consegna incompleta, danni, sostituzioni, eccezione Invoice/PO/Receiving | Responsabile Acquisti; Receiving carica soltanto quantità fisiche effettive |
| P1 | Compensation | Payroll in attesa di approvazione, overtime multisede o riconciliazione anomala | Management/Finance autorizzati; nessuna esposizione a server |
| P1 | Selection / Recruitment | Colloquio programmato, CV in revisione, conferma hire, Training da avviare | Responsabile Selection; verifica identità candidato/staff |
| P1 | Kitchen / Pass / Kitchen Call | Richiesta Help, ticket bloccato, ordine pronto senza runner | FOH/BOH responsabile turno; eventi real-time con id ordine e deduplica |
| P2 | Clover / POS | Scarico fallito, disallineamento ordinazioni o ID dipendente | Registry / responsabile tecnico; non creare nuovi ordini per risolvere alert |
| P2 | Wines / Visual Menu / Knowledge | Nuovi piatti o informazioni cambiate, corso da aggiornare | Trainer e Knowledge/Training; non evento per ogni consultazione |
| P2 | Control Center / Development | Evidenza di componente bloccato o collaudo scaduto | Owner o Project Management, soltanto se assegnazione esplicita |

Ciascun evento dovrà avere: `source_domain`, `source_reference` stabile,
processo proprietario, `company/site` quando applicabile, priorità,
motivo, risultato atteso, link al record originale, destinatario
identificato da Organization, evidenza di chiusura. Riattivazioni e
replay devono essere idempotenti.

Il percorso di collaudo obbligatorio è **evento originale → routing
Organization → MyRF della persona autorizzata → data programmata →
azione nel modulo sorgente → completamento/evidenza → verifica →
Daily Brief successivo**. Se la sorgente non produce l'evento reale,
MyRF non deve inventarlo.

## Conclusione esecutiva

**Produzione RF Management: verificata. Integrazione dati di tutti i
moduli: non ancora completata.** La mera disponibilità delle pagine non
dimostra che le informazioni confluiscano nel pannello MyRF.
Gli interventi indicati sopra sono sviluppi dei singoli produttori,
da collaudare in staging prima di qualsiasi estensione ai dati e
ai privilegi della produzione.

**Audit read-only**: nessuna modifica ai pagamenti, agli ordini,
alle giacenze, alle assegnazioni del personale o alle credenziali.
