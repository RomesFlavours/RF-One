# RF1 – Mondo parallelo e doppio rilascio

**Decisione del Product Owner, 23 dicembre 2026.** A ogni futuro rilascio RF1 originato da un ambiente di sviluppo locale corrisponde un rilascio della **stessa revisione Git** sia in staging sia in produzione. Lo staging si aggiorna e si collauda **prima** della produzione: se il test fallisce, la produzione non viene rilasciata. Non basta che due servizi mostrino lo stesso numero di versione: devono essere build riconducibili allo stesso commit immutabile.

## Ricognizione AWS live del 23 dicembre 2026

- Produzione: App Runner `rfone-web`, database `rfone-dev` (RDS PostgreSQL). Altri servizi App Runner indipendenti: Tips, Training, Selection, Kitchen, Kitchen Board, Kitchen Call, Conoscenza, oltre ad app di test.
- Test esistenti: `rfone-staging-management` e `rfone-staging-world`, entrambi RUNNING, su RDS privato e cifrato `rfone-staging-quarantine`, con DB/user `rfone_staging_management`/`rfone_staging_app` e security group separati.
- `rfone-staging-world` ha l'intero codice Web del bundle di dicembre, ma al 23/12 la home abilita soltanto MANAGEMENT, PROJECTS e ORGANIZATION; **non è ancora la replica completa e funzionante**.
- La produzione `rfone-dev` risulta `PubliclyAccessible=True` da AWS RDS. Questo è un attributo di configurazione: l'accesso effettivo va distinto dalle regole del security group, che nell'audit permettevano la porta PostgreSQL solo ad altri security group. Eseguire un controllo specifico prima di decidere cambiamenti di rete.
- La revisione staging non può essere assunta coincidente con quella production: immagini diverse e rilasci storici indipendenti.
- Il report Claude precedente non aveva accesso AWS e concludeva erroneamente che staging non esistesse. Il suo rilievo sull'assenza di una procedura automatica di doppio rilascio rimane sostanzialmente corretto.

## Invarianti obbligatori

1. Nessun database, URL di accesso o segreto condiviso tra stage e produzione. I segreti di autenticazione devono essere creati per lo staging; non copiare password, password hash, chiavi bancarie, token Clover, SMTP o provider live.
2. Le importazioni in staging usano copie anonimizzate o dati sintetici con le stesse relazioni; gli aggiornamenti di test non modificano conti, ordini, POS, messaggi o payroll reali.
3. Le integrazioni devono avere mock/sandbox verificabili: Clover lettura da fixture, POS senza invio ordini, email in capture, pagamenti non operativi, ricevute e report marcati TEST.
4. Ogni pagina visibile nella Home staging deve essere collegata a una route collaudata. Evitare moduli vuoti, link alla produzione o link pubblici a servizi non protetti.
5. A ogni deploy: tag e commit, migrazioni indipendenti, health check, prova login, prova funzionale, controllo dei permessi, blocco operazioni reali, prova persistenza e verifica rollback. Registrare gli esiti separati.
6. Il rilascio di un servizio non equivale al rilascio di tutte le sue dipendenze; aggiornare una matrice per RF-One Web, Tips, Training, Selection, Kitchen, Kitchen Board/Call, Bank, Compensations e processi ECS.

## Procedura di rilascio dal PC Windows

`dual_release.py` è un **orchestratore minimo per il servizio Web**; non sostituisce la pipeline completa di build, migrazione e test e non è ancora un sistema di CD per tutti i servizi. Usa AWS CLI già configurata (`rfone-dev-login`) e due immagini ECR già costruite dallo stesso commit (tag contenenti le prime 12 cifre dello SHA). Durante il preflight risolve i tag a digest immutabili.

```powershell
python "03 Software/Infrastructure/staging/dual_release.py" `
  --commit <SHA-GIT-40-CARATTERI> `
  --production-image <ECR-PROD-IMAGE-CON-TAG-SHA> `
  --staging-image <ECR-STAGE-IMAGE-CON-TAG-SHA>
```

Di default non modifica AWS. Per eseguire un rilascio, aggiungere `--execute --stage-check path\to\e2e_stage.py`. Lo script aggiorna **prima** `rfone-staging-world`, attende lo stato `SUCCEEDED`, controlla la pagina di accesso e avvia il test obbligatorio; solo se passa modifica `rfone-web`. Se una fase fallisce, segnala `RELEASE STOPPED` e non nasconde l'esito parziale.

L'orchestratore **non deve essere considerato una pipeline completa** finché non vengono automatizzati: 1) build riproducibile da commit, 2) migrazioni e rollback su entrambi i DB, 3) suite funzionale dei servizi, 4) doppio deploy dei servizi separati, 5) verifica sicurezza e performance. Queste sono condizioni di completamento, non promesse già realizzate.

## Piano di completamento

| Componente | Stato 23/12 | Prossimo gate |
|---|---|---|
| MyRF, Management | Ambiente stage funzionante | Test create→assign→update→verify con due account distinti |
| Project Management, Organization | Rotte stage rispondono | Test scrittura e permessi su dati isolati |
| Registry | Non pubblicato come replica stage | DB stage, account collegati, permessi e Clover mock |
| Bank | Pacchetto di collaudo separato | Autenticazione, database persistente e integrazione contabile |
| Training, Selection, Compensation | Non collaudati nello staging completo | Build compatibile, fixture, email capture, flusso end-to-end |
| Tips | Servizio produzione indipendente | Replica stage con dataset fittizio e calcolo senza pagamenti |
| Kitchen/Board/Call | Servizi produzione indipendenti | Replica con ordini sintetici e notifiche non live |
| POS, Clover Acquisition | **No live writes in stage** | Sandbox/mocks espliciti e audit blocchi rete |
| Conoscenza e altri servizi | Da duplicare e integrare | Servizi e segreti separati con test su ACL |

Lo staging non è accettato come "mondo parallelo completo" finché ogni modulo e ogni flusso interno non abbia superato i propri test con scritture isolate e gli esiti non siano registrati.