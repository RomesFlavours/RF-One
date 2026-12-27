# MyRF — Mostrare i moduli soltanto quando collegati

## Regola
**MyRF Connected Modules** e **RF-One Modules navigation** sono
sezioni diverse. La prima presenta soltanto sorgenti che MyRF legge
effettivamente e che l'utente è autorizzato a consultare; la seconda
conserva le applicazioni pubblicate e i collegamenti precedenti.
Un Domain elencato in RF-One non è automaticamente integrato in MyRF.

## Sorgenti già verificate
- RF Management: ManagementActivity e stato delle assegnazioni.
- Project Management: ProjectTask incompleti con identità confermata; chi
  dispone soltanto del permesso Management.personal raggiunge esclusivamente
  la propria sezione My Activities, non l'intero dominio Projects.
- Training: corsi assegnati tramite identità RF-One/Training.
- Tips: solo la parte di Attention realmente instradata, esclusivamente
  se la destinazione Tips è consentita nell'ambiente e l'utente ha accesso.
  Non dichiarare completo il motore di Tips da questo collegamento.

Un modulo senza attività correnti può essere collegato (0 incarichi).
Al contrario un modulo con dati ma senza permessi o un connettore
verificato non va mostrato nell'elenco MyRF delle integrazioni.

## Per i prossimi moduli
Collegare Bank, Purchasing, Compensation, Selection, Kitchen/Board/Call,
POS e Inventory con un adattatore di lettura o producer verificato contro
la fonte autorevole. Soltanto dopo audit end-to-end e controllo permessi
aggiungerlo al registro delle sorgenti connesse. Non modificare la home
per ogni nuovo componente.

## Rilascio
L'overlay non modifica l'anagrafica, le tabelle, i processi dei moduli,
le autorizzazioni, l'Operational Inbox, il Control Center, Performance,
My Schedule o la navigazione RF-One. Rilasciare soltanto su RF1W staging,
base image digest esatto, con UAT Owner/Manager/Employee. Nessun merge
su main né deploy in produzione.
