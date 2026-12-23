# RF-One — Staging parallelo e rilascio doppio
**Decisione Product Owner: 2026-12-23**

## Regola obbligatoria per ogni futuro rilascio
Un deploy di software RF-One dalla copia locale verso produzione deve aggiornare **anche lo staging**, dalla **stessa revisione Git**, con build tracciabili. Lo staging deve ricevere e superare i test prima di procedere con la produzione. Il solo stato `RUNNING` non certifica che il modulo funzioni. Registrare sempre SHA, immagine/digest, migrazioni, esito test e timestamp **per ciascun ambiente**; non dichiarare completato il doppio rilascio se una metà fallisce.

## Ambiente AWS verificato direttamente il 23/12/2026
- Produzione: `rfone-web` e altri App Runner indipendenti (`rfone-tips`, `rfone-training`, `rfone-selection`, `rfone-kitchen`, Kitchen Board/Call e Conoscenza), con PostgreSQL operativo `rfone-dev`.
- Staging esistente: `rfone-staging-management` — RUNNING — `https://pnmj3r2dqp.us-east-1.awsapprunner.com/`.
- Mondo parallelo: `rfone-staging-world` — RUNNING — `https://ztfr9wqfvq.us-east-1.awsapprunner.com/`.
- Staging usa RDS dedicato `rfone-staging-quarantine`, **privato, cifrato e diverso dalla produzione**, con VPC/security group isolati. Senza token provider/SMTP reali.
- RF1 World include codice Web, ma la home mostra ancora solo Management, Projects e Organization. **Non è la replica funzionale completa dei moduli**.
- Un test HTTP autenticato su DB isolato ha riportato 200 per Home/MyRF/Management/Projects/Organization; Registry/Compensation/Selection/Bank/Wines/POS ecc. non sono ancora stati collaudati e pubblicati in modo completo. Kitchen ha restituito 404 per `/kitchen`; Training ha restituito 302 verso `/`.
- Il report Claude senza accesso AWS era datato/incompleto quando diceva "lo staging non esiste". Resta valido il rilievo sulla mancanza della pipeline di rilasci accoppiati.
- RDS produzione `rfone-dev` riporta `PubliclyAccessible=True`, ma la raggiungibilità reale dipende dai security group; non affermare che sia liberamente accessibile da Internet senza verificarli.

## Vincoli di sicurezza
1. Staging e produzione **non** condividono DB, segreti, session keys, API token o dati transazionali modificabili.
2. Usare dataset sintetici/anonimizzati con relazioni coerenti; niente copia di password, hash, routing bancari, dati sanitari, dati candidati o allegati sensibili in stage.
3. Le azioni stage su Clover, pagamenti, email, telefonia, contabilità live, POS e fornitori devono essere intercettate tramite mock/sandbox e verificate con test che provino *zero effetti esterni reali*.
4. Ogni modulo della home stage è visibile solo se l'account vi può accedere e la route ha superato test autorizzati di lettura/scrittura su dati isolati.
5. Un rilascio in stage che fallisce blocca la promozione in produzione; conservare precedente tag e procedura di rollback su entrambi.
6. La produzione non deve mai essere modificata dal lavoro di ricostruzione dello staging, eccetto un successivo deploy espressamente previsto dalle procedure approvate.

## Da completare prima della dichiarazione "mondo parallelo"
- Build riproducibili con CI da uno SHA, staging-first, migrazioni indipendenti, e2e e rollback.
- Replica testata RF-One Web/Registry/Bank/Management/Projects/Organization/Compensation/Wines/POS.
- Servizi separati staging Tips, Training, Selection, Kitchen, Board, Call, Conoscenza e relativi job ECS.
- Sandbox/fixture per ogni connettore e upload file, email capture, accessi di prova e permessi.
- Matrice pubblica di disponibilità che nasconde link morti e parti non rilasciate.
- Collaudo end-to-end Pino→Manager→MyRF→risultato→verifica con account staging associati a Registry.

**Stato: staging parziale realmente esistente; il mondo parallelo completo è ancora da costruire.**