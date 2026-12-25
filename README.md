# PrivateDiff

Tool (Python, solo libreria standard) per creare e applicare patch in un
formato proprietario pensato per condividere **solo le nostre modifiche**,
senza includere testo del codice base nel file di patch.

## Perché un formato diverso dal diff unificato

Un `.patch` normale contiene, in chiaro:

- le righe **rimosse** dal base (testo originale, riga per riga)
- 3 righe di **contesto** attorno a ogni modifica (con `-U0` sparisce il
  contesto, ma le righe rimosse restano)

PrivateDiff contiene invece solo:

- percorsi relativi dei file e numeri di riga/quante righe si tolgono
- **hash SHA-256** del segmento rimosso e delle righe-àncora vicine
  (riga precedente / successiva) — nessuna riga originale viene scritta
- le **righe aggiunte**, che sono codice nostro

Chi riceve il patch deve già avere l'albero base: gli hash servono a
verificare che il base corrisponda a quello contro cui la patch è stata
generata, e a **rilocare** gli hunk se i numeri di riga sono slittati,
senza bisogno del contesto testuale.

Limiti onesti del formato:

- un hash di una riga corta e prevedibile è in linea di principio
  attaccabile a dizionario: il formato evita di *riprodurre* il testo,
  non è cifratura
- `--prefix-chars N` (default 0, disattivo) aggiunge per hunk i primi N
  caratteri della prima riga rimossa/àncora in `hint` (base64, che è una
  codifica non una cifratura): non aumenta la forza dell'hash, rende il
  patch leggibile a colpo d'occhio prima di applicarlo esponendo però
  quei pochi caratteri per hunk. Per la massima riservatezza: 0
- i file binari non sono supportati (la patch li marca e l'applicazione
  fallisce in modo esplicito invece di corrompere dati)
- il patch da solo non concede alcun diritto sul codice base: serve una
  copia legittima dell'albero di partenza

## Formato (`*.pdiff`)

```text
PRIVATEDIFF/1 sha256
@file path/relativo.cpp
@hunk at=<indice 0-based> del=<n> sha256=<hash segmento rimosso> prev=<hash riga prima|START> next=<hash riga dopo|EOF> csha256=<hash canonico> cprev=<...> cnext=<...> [hint=<base64 primi N caratteri>]
+<riga aggiunta>
@newfile path/nuovo.h lines=<n>
+<riga aggiunta>
@deletefile path/vecchio.cpp sha256=<hash intero file>
@binary path old_sha256=<...> new_sha256=<...>   (non applicabile: errore esplicito)
@end
```

Le righe aggiunte senza newline finale sono seguite dalla riga marker
`\ No newline at end of file` (come nei diff unificati).

## Uso

```bash
# crea un patch confrontando due alberi (base -> modificato)
python privatediff.py diff <base_dir> <modified_dir> -o modifiche.pdiff
# opzionale: anteprima leggibile dei primi N caratteri della riga toccata per hunk
python privatediff.py diff <base_dir> <modified_dir> -o modifiche.pdiff --prefix-chars 8

# verifica senza scrivere nulla
python privatediff.py check modifiche.pdiff <target_dir>

# applica (atomico sugli scritture: se un hunk non si applica, non scrive nulla)
python privatediff.py apply modifiche.pdiff <target_dir>
```

L'applicazione prova prima la posizione esatta; se l'hash non combacia
cerca l'unico punto del file dove segmento (o coppia di àncore, per le
inserzioni pure) combacia. Zero o più di un candidato = errore e nessuna
scrittura.

## Test

```bash
python -m unittest discover -s tests -v
```

I test usano solo file sintetici: verificano round-trip diff→apply,
assenza dei sentinella del base dal testo del patch, rilocazione con
righe inserite prima, rilevamento manomissioni con atomicità, e
new/delete file.

## Licenza

Strumento nostro, MIT (vedi `LICENSE`). I sorgenti su cui le patch
operano restano soggetti alle loro rispettive licenze.
