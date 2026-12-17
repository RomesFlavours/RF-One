# Decisioni RF1 — registrazioni versionate

Questo file non ricostruisce lo storico del registro locale, assente dal ramo di partenza della PR #50.
Contiene esclusivamente le decisioni verificate per questa PR.

## 2026-12-16 / 2026-12-17 — Registry → Clover (PR #50)
- Il salvataggio della scheda sincronizza immediatamente nome e ruoli operativi per sede; l'identità e lo storico RF-One restano invariati. Esito distinto per merchant, con verifica di ritorno; in caso di errore il salvataggio Registry rimane e può essere ripetuto.
- P1, approvazione della correzione dopo l'audit: conservare i ruoli esclusivi Clover e i ruoli di accesso POS protetti (Admin, Manager, Owner); mostrare aggiunti, rimossi e conservati. Il mapping General Manager → Admin resta valido. La stessa regola vale per Apply e per il flusso condiviso di assunzione.
- Non estendere il perimetro della PR a email, telefono o cancellazione/disattivazione non verificata.
- Nessun merge o deploy prima delle verifiche C1–C3: sandbox, anteprima WP/MD, configurazione/permessi/egress e How Works.

Specifica canonica: [REGISTRY_ROLE_DEPARTMENT_MAPPING_20261122.md, §8–8.1](01%20Domains/Business%20Domain/Restaurant/Organization/REGISTRY_ROLE_DEPARTMENT_MAPPING_20261122.md).
