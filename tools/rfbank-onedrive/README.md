# RFBank su OneDrive | 18 dicembre 2026

Il lavoro di sviluppo si trova in `%OneDrive%\AI-RF-ONE\Bank\Sviluppo`.
Il branch Git deriva da RF-One main 2803dcf. I sorgenti di app corrispondono ai percorsi sotto `03 Software`.
Gli script qui archiviati si eseguono dalla cartella Sviluppo sincronizzata, che contiene anche app, runtime e prova.
Il checkout Git da solo non contiene dati, runtime o backup.

## Cambio di PC

Chiudere la sessione locale sul primo PC e attendere la sincronizzazione completa di OneDrive su entrambi.
Usare la copia di studio su un solo PC per volta. Evitare accessi contemporanei al file SQLite.
Dalla cartella Sviluppo, in PowerShell, avviare `.\runtime\python.exe -B prova.py`.
Aprire [Movimenti](http://127.0.0.1:5192/bank/movimenti) oppure [Carica e riconcilia](http://127.0.0.1:5192/bank/work).
Il server di prova usa accesso automatico locale, porta 5192 e `prova/rfbank-demo.sqlite3`. Non esporlo in rete.

## Stato verificato

- 3.299 movimenti e 758 collegamenti a documenti di studio. Non rieseguire il recupero per riprendere il lavoro.
- Gli arricchitori sono consultabili e filtrabili. Le associazioni storiche non vengono ricalcolate automaticamente sui nuovi file.
- Le decisioni importate conservano riferimenti alle regole AI, ma il catalogo locale delle regole e' vuoto.
- Il controllo di completezza precede le proposte da confermare. La classificazione manuale resta disponibile in Movimenti.
- I test Python dipendono dalle cartelle di prova e dai backup locali. Il test JavaScript si esegue in RF-One Web con `node tests/movements_ui.cjs`.
