# Registry / Restaurant Organization — Ruoli, reparti e sorgenti
**Decisioni funzionali consolidate al 22 novembre 2026**  
**Stato:** specifica di responsabilità e mapping approvati; lo stato runtime AWS indicato nei report di rilascio deve essere verificato separatamente.  
**Ambito:** anagrafica, ruoli e reparti; **non** modifica Clover, Tips, Compensation o Bank.

## 1. Autorità e responsabilità
- **RF-One Registry** custodisce l'identità canonica della persona, il ruolo organizzativo e il reparto configurato in RF-One.
- **Clover** è una possibile sorgente del ruolo operativo POS; il ruolo Clover **non** determina da solo l'organizzazione canonica e non conferisce automaticamente ruoli fuori dall'ambito previsto.
- Per le persone non importate da Clover, Registry deve supportare i flussi approvati di inserimento manuale e da Training/Selection. La presenza di un importatore Clover non costituisce dipendenza obbligatoria dell'anagrafica.
- La classificazione **FOH/BOH** appartiene a Registry per i ruoli operativi e non definisce di per sé il WHY contabile in Bank.
- I ruoli POS/Registry sono distinti dalle autorizzazioni di accesso e dalle regole di ripartizione Tips.

## 2. Reparti e tabella ruolo/reparto
- `Restaurant Operations` rimane l'area organizzativa.
- `FOH` e `BOH` sono **reparti** all'interno di Restaurant Operations, non domini distinti.
- La mappatura è una tabella **configurabile in Anagrafica → Reparti e ruoli** e può differire per sede.
- I ruoli RF-One **Server**, **Host**, **Cook**, **Dishwasher**, **Server Help** sono distinti. **Server Help è un ruolo autonomo FOH**, non alias di Server.
- Mapping approvato dell'Excel storico: `2-Serv → Server / FOH`; `3-Host → Host / FOH`; `4-Cook → Cook / BOH`; `6-Dish → Dishwasher / BOH`.
- Dati Clover WP: `Server` e `Host` → FOH; `Team Leader` → FOH nell'ambito già approvato; `BOH` → reparto BOH, ruolo RF-One specifico non presumibile.
- `Manager`, `Admin`, `Employee`: **non** dedurre automaticamente FOH/BOH senza conferma di ruolo funzionale.

## 3. Import Clover (se attivato)
- Riutilizzare **l'importatore esistente**; niente secondo sincronizzatore.
- Le identità sono ricondotte ai codici sorgente e agli identificativi canonici, con protezioni contro duplicati.
- Per ogni sede, la modifica di ruolo chiude l'assegnazione precedente e ne apre una nuova, conservando lo storico.
- Quando una persona scompare dalla fonte Clover, chiudere l'assegnazione proveniente dalla sorgente **senza eliminare la persona**.
- Le assegnazioni manuali e la documentazione storica non vengono sovrascritte da una sincronizzazione.
- Winter Park e Mount Dora sono contesti separati: una persona può operare in entrambe le sedi senza duplicare la sua identità.
- Una seconda importazione dello stesso contenuto deve essere idempotente.
- Nessun import di vendite MD è implicitamente autorizzato dal recupero dei suoi dipendenti.

## 4. Dati storici Excel
Il file storico `2026 - WP Control Bank.xlsb`, foglio `Note`, è fonte di identità, reparto e ruolo storico:
- dal report di confronto: 57 righe con nome/ID, 56 persone distinte, 48 persone con ruolo/reparto documentati, tutte 56 già riconciliate in Registry via identificativo Clover;
- **non** trasferire in Registry dati bancari, coordinate di deposito, stipendi o telefoni per il solo scopo della classificazione ruoli;
- non dedurre lo stato di servizio attuale dall'Excel;
- se ruolo storico e ruolo Clover corrente differiscono, preservare la distinzione temporale, non sovrascrivere il presente con il passato.

## 5. Confini verso altri domini
- **Tips** usa il ruolo valido nel tempo e la corrispondenza di Registry; mantiene le proprie politiche e percentuali di distribuzione.
- **Compensation** mantiene condizioni retributive indipendenti da un cambiamento automatico del ruolo Clover; nessun ricalcolo automatico dei periodi approvati.
- **Bank** può utilizzare il reparto come elemento gestionale quando sarà progettato, ma la classificazione WHO di gruppo resta autonoma e non coincide con FOH/BOH.
- **Training e Selection** possono creare/riutilizzare la persona canonica, secondo specifiche approvate separatamente.

## 6. Stato e verifiche
Il report del rilascio Registry del 21/11 riferisce: WP sincronizzata, tabella FOH/BOH e pagina attive su AWS, storico Excel caricato, Mount Dora non sincronizzata in quel rilascio. Sono **evidenze di report**, non un'attestazione indipendente del runtime AWS da parte di questo audit.

Il piano `REGISTRY_CLOVER_DEPARTMENTS_RELEASE_PLAN.md` nel branch `feature/registry-clover-departments` contiene lo stato originario **prepared, not executed** ed è storico; il successivo `CLOVER_MULTISITE_RELEASE_PLAN.md` nel branch `feature/clover-multisite-registry` è un piano per la fase multisede, non prova di deploy.

## 7. Divieti
Nessun aggiornamento di dati AWS, nessun import o deploy implicito e nessun nuovo modello organizzativo oltre le corrispondenze approvate. Se il codice attuale differisce, aprire un rilievo di conformità, non riscrivere la specifica per giustificarlo.

## 8. Direct Registry → Clover writes (Product Owner, 2026-12-16)

This decision extends the November scope to authorized outbound Clover employee writes.
Saving a new person or an existing person's profile is the immediate trigger
for the same person's Clover employee in each affected restaurant with a
Registry role. The canonical RF-One card is saved first; the same request
creates or updates the linked Clover employee (name and site-specific roles),
using the existing merchant-specific writer, role mapping, identity checks and
RF-One custom identifier. Read back the result; report failed, uncertain or
partial site outcomes explicitly without discarding the Registry save. Repeat
the same card save to retry. Site-wide Apply remains an administrative
reconciliation tool, not a prerequisite for normal Registry saves.

Only name and roles are synchronized; do not send Registry email, phone or
other personal/account details. Do not delete an employee on Clover. The
Product Owner requested non-destructive deactivation at the affected site when
the last role is removed or the person leaves, but explicitly declined the
Clover DELETE endpoint. Keep the existing Clover employee and roles until a
non-destructive mechanism has been verified and approved; report that boundary
to the operator. Preserve canonical identity, assignments and history. No
changes to payroll, Tips or Training policy.

### 8.1 Preservation of Clover access roles (Product Owner, 2026-12-17, PR #50 audit P1)

Registry governs assignments of operational roles in its active catalog (including recognized
aliases and Trainee). The same safe rule applies to immediate save, the administrative preview/apply,
and the shared hire flow: retain existing Clover-only roles and native POS access roles
Admin, Manager and Owner, by their existing Clover IDs, even when absent from the person's
Registry assignments. The existing General Manager → Admin mapping may still assign Admin.
Removal of a protected role requires a separate explicit action on Clover; Registry never
implicitly revokes it. Other operational roles can be added or removed per site according to
Registry. Roles outside the active catalog are preserved by default.
*Amended by §8.2:* Clover keeps one role per employee per merchant, so "added or removed" means
the one Clover role is replaced, and the generic Clover role Employee is not preserved.
Show the added, removed and protected roles kept per site; for updates report the read-back result,
not an unconfirmed prediction. Preview is read-only. No new email, phone, DELETE or deactivation
behavior. Release remains blocked until C1–C3 in the 17 December PR #50 audit are verified.

### 8.2 One Clover role per employee per merchant (Product Owner, 2026-12-17, PR #50)

Production test C1 (17 December 2026, Mount Dora test employee RF1-TEST-PR50) showed that Clover keeps
exactly one role per employee per merchant: an update carrying several role IDs keeps only the first.
No official per-employee endpoint adds or removes a single role; the role-level `employeesRef` endpoint
changes the assignments of the whole staff and is not used. The Product Owner approved four rules. They
apply to the immediate Registry save, the site preview/apply, the shared hire flow (Training) and
confirm hire, independently for each site (Winter Park and Mount Dora are separate merchants):

1. **Protected roles.** Admin, Manager and Owner present on Clover are kept, whatever the Registry
   roles. Other Clover-only roles (outside the Registry catalog) are not removed automatically.
   Exception: the generic role Employee (rule 4). The General Manager → Admin mapping still applies.
2. **People with more than one role.** Registry keeps allowing several roles per person and site.
   When a site has more than one, the person editor asks which one is synchronized to Clover for
   that site ("Role on Clover", stored on the person's company membership). RF-One never chooses:
   without a choice nothing is written to the roles and the outcome asks for the choice. The choice
   must be one of that site's roles; removing the chosen role clears it.
3. **Training.** A new Clover employee in Training gets Trainee. A person who already has an
   operational role on Clover keeps it during Training. Confirming the hire records the planned role
   as the Clover choice for that site and synchronizes it, subject to rules 1, 2 and 4.
4. **Employee.** The generic Clover role Employee is not protected: the Registry role replaces it.

The name is synchronized in every case, also when the role is kept. Preview and outcome messages show
the rule applied, the role added, removed or kept and the reason; the audit log records the rule
(`CLOVER_ROLES_FROM_REGISTRY`, `CLOVER_REGISTRY_SAVE`) and every change of the Clover choice
(`CLOVER_ROLE_CHOICE`). No other functional rule is introduced.
