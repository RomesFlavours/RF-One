# RF1W — Registro di riallineamento (24 dicembre 2026)

**Destinazione:** ambiente di staging e collaudo RF1W. **Nessuna autorizzazione implicita al deploy in produzione.** Il computer locale non può essere ripulito prima di un collaudo completo e di backup verificati.

## Baseline e branch di integrazione

- GitHub baseline: `main@3372dfedfa9297f85ff35e643f8e5343f7808421`.
- Branch integrativo: `integration/rf1w-consolidated-20261224`; questo NON è `main`.
- PR confluite solo nel branch RF1W: **#71** MyRF/Projects, **#72** staging guard/dual-release, **#73** Bank da OneDrive/Git, **#75** Registry canonical roles, **#76** Functional Flow First, **#78** Registry identity happy path.
- Correzioni successive nel branch RF1W: collisione degli identificativi Alembic `m1e120261222` (Management ora `mgm120261224`), errore del filtro data/ora in Management, riparazione strettamente SQLite dei riferimenti alla vecchia tabella Bank per tabelle vuote (mai PostgreSQL).

## Risultati effettivamente verificati

- Inventario live AWS: Web, Tips, Training, Selection, Kitchen, Board, Call e altri servizi con tag/digest indipendenti. Essere in `main` non dimostra automaticamente che tutti i servizi di produzione siano inclusi nel bundle.
- Il servizio RF1W esisteva ed era RUNNING; database e riferimenti ai segreti risultavano diversi dalla produzione. Esiste anche una RDS clone separata. Questo non certifica che tutte le integrazioni siano isolate.
- È stata richiesta una snapshot RDS **solo staging** prima delle migrazioni; lo stato iniziale era `creating`; esito finale ancora da verificare.
- Docker build e compileall della versione di integrazione riusciti.
- Primo test: collisione Alembic riprodotta e corretta nel branch.
- Secondo test: bug Jinja/Management riprodotto e corretto nel branch.
- Terzo test: **PASS** MyRF↔Projects, Compensation, Tips validation, Registry↔Clover simulato. **FAIL** Bank import su SQLite vergine per vincolo storico `bank_import_batches__old`; **FAIL** vecchio test Training che richiama il precedente endpoint, mentre il percorso corrente usa `/training/manage/students`. La riparazione SQLite è stata aggiunta DOPO quel test, e richiede nuovo collaudo. I test Training correnti vanno eseguiti separatamente.
- Build successiva di codice con riparazione SQLite richiesta; **stato ed esiti NON verificati**.
- Su ECR è stato osservato un tag sperimentale `rf1w-17f77a8a378d` creato da un `post_build` che si è eseguito nonostante un test fallito: **NON autorizzato per il deploy**.

## Dati Bank

- Copia locale OneDrive identificata e verificata in lettura tramite SQLite (integrity e foreign keys OK), con movimenti e riconciliazioni del 24 dicembre. Non sovrascriverla con i dati Bank in produzione.
- L'oggetto dati definitivo da importare nello staging non risultava presente nell'ultimo controllo. Lo script locale per l'importazione una tantum esiste ed effettua check, upload non sovrascrivente e verifica dell'hash.
- Esistono immagini/pacchetti AWS Bank UAT più recenti della produzione, ancora da ricondurre a codice, dati e permessi testati.

## Sviluppi ancora da allineare o verificare

1. **RF1W Web**: certificare ultima build e smoke test reali senza cambiare produzione. Conservare l'entrypoint e i blocchi di staging preesistenti, non sostituirli con il Dockerfile di produzione senza revisione.
2. **Schema**: confermare snapshot RDS, verificare migrazioni e integrità sul DB di staging con utente stage; mai su `rfone-dev`.
3. **Registry/Training/Selection**: prova completa candidato→studente→dipendente, identità canoniche, ruoli multisede, nessuna operazione Clover live.
4. **Compensation/Tips**: calcolo e consolidamento su fixture di entrambe le sedi, senza pagamenti.
5. **Bank**: importare e collegare i dati di studio conservando riconciliazioni; verificare WHO/WHY/WHAT, salvataggi, condivisione identità RF1W e ripetibilità.
6. **Talent Profiling**: recuperare le revisioni locali e i pacchetti AWS Rev. 2.2/2.2.2, integrazione con Selection/Training, test indipendente.
7. **Mercury, POS, Kitchen, Board/Call, Conoscenza, Wines, workers ECS**: inventario del codice effettivamente live, replica stage autonoma e verifica dei blocchi su pagamenti, ordini, mail e sincronizzazioni reali.
8. **PC locale/OneDrive**: inventario worktree, stash, file non versionati, SQLite, media, CV, fatture, chiavi; backup cifrati e checksum. Non cancellare finché nessun componente dipende da file solo locali.

## Gate finale

RF1W può essere dichiarato **ALLINEATO** soltanto con: commit e digest per componente; PostgreSQL staging e dataset Bank verificati; ambiente senza chiavi/azioni live; migrazioni applicate; test HTTP end-to-end con account/ruoli isolati; persistenza e rollback provati; verifica che nessun sorgente essenziale rimanga soltanto su PC/OneDrive; elenco di eventuali esclusioni approvate.

**Stato a questa revisione:** integrazione sorgenti avviata e bug importanti corretti, ma **RF1W completo NON ANCORA CERTIFICATO**. Non dichiarare completato il deploy o la pulizia del PC.


## Integrazione aggiuntiva e blocchi verificati (24/12, audit conclusivo di questa sessione)

- **PR #81** integrata in RF1W: il ramo `refactor/registry-flow-first-integration-20261224` aggiunge la riconciliazione background delle identità Clover/Registry e i relativi test.
- **Ultimo lavoro Bank locale recuperato da OneDrive**: `bank_movements.py`, `static/js/bank-movements.js`, `templates/bank_movements.html`. Il diff ha evidenziato il flusso WHO-merchant del 24 dicembre (solo proposte RULE / NEEDS_HUMAN_REVIEW, nessuna conferma contabile automatica). Portati nel ramo RF1W anche i quattro script Bank UAT sotto `03 Software/Infrastructure/staging/bank_uat/` (importatore SQLite controllato, SSO a ticket monouso, test SSO e audit WHO). Le copie temporanee `.txt` create per il recupero sono state eliminate dal OneDrive; gli originali NON sono stati cancellati.
- **Snapshot RDS staging** `rfone-staging-quarantine-pre-rf1w-20261224`: stato AWS verificato `available`.
- **Audit ECS in sola lettura riuscito (exit 0)** usando il security group staging Admin già esistente, senza alcuna modifica alla rete. Schema: database `rfone_staging_management`, utente `rfone_staging_app`, Alembic `r3b120261216`; 5 attività Management, 0 movimenti finanziari e 0 batch Bank, 0 routine, 0 record banking e 0 controlli mensili. Le tabelle Management esistono già con colonne attese: la nuova migrazione NON deve ricrearle né cancellarne i dati.
- Il test di rete ECS iniziale aveva fallito per security group errato del task; il secondo con il security group Admin corretto ha letto il DB. Non è stata modificata alcuna policy AWS.
- **Immagine AWS corrente RF1W verificata**: `rfone-staging-world` RUNNING, tag `registry-canonical-20261224-r2`, digest base `sha256:6cd2b63f13f3b4c0045ca43c81a3476f8688fe0b1830ec15b2ef92921bca1fb4`. Il runtime `staging_wsgi.py` mantiene un blocco preflight sul database e una allowlist di rotte limitata a Management, Projects e Organization. Registry, Bank, Tips, Training e Selection non diventano automaticamente disponibili replicando il codice.
- Un Dockerfile dedicato `03 Software/Infrastructure/staging/Dockerfile.rf1w` conserva le guardie e copia il codice recente. La compilazione ha avuto esito positivo, **ma i test non sono stati superati**: lo schema Alembic della fusione produce almeno tre teste (`m1e120261222`, `m2e120261222`, `mgm120261224`). La rimozione della sola migrazione storica di staging `s1r120261223` non risolve l'intero grafo. Serve audit degli ulteriori file migrazione presenti nell'immagine AWS, prima di aggiornare il servizio. Nessun deploy.
- La migrazione Management `mgm120261224` è stata resa non distruttiva quando trova tutte le tabelle già presenti, con verifica di colonne, vincoli e indici. Anche questa modifica resta **da collaudare** su PostgreSQL staging; nessun `alembic upgrade` è stato eseguito sul database.
- L'archivio S3 `source/bank-uat-local-source-20261223.zip` contiene 1.265 file e programmi Bank UAT; non costituisce prova di importazione della copia SQLite aggiornata. La copia locale verificata (3.299 movimenti, 3.496 spiegazioni) **non è ancora stata caricata in RDS staging**.
- **Stato finale verificabile:** sorgenti consolidati sul branch dedicato; backup PostgreSQL disponibile; AWS produzione invariata; RF1W in esecuzione ma **NON aggiornato alla build integrata**, non collaudato integralmente. **Pulizia del PC NON autorizzata** finché i file non versionati e i database locali non sono salvati e verificati in remoto.

