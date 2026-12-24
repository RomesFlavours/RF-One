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
