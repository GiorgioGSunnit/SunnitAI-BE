# Loading a law on be2

All of these commands are Flav's to run. be2 is `sunnit@185.199.24.31`; the code lives in `/opt/sunnitai-be` (root-owned, hence `sudo`). Nothing here touches the chatbot. The V2 steps after a load are in SunnitAI-V2 `docs/after_loading_a_law.md`.

## 1. Put be2 at the fixed commit and restart the ingest daemon

The branch is `ingest-rubrica-rule-b`, at `ab6f744`. be2 runs `ed489d3` (1 Dec) plus its own `lex_package/analisi_parallel.py`. That file differs from the repo by design: never ship it, never "fix" it.

Ship every non-test file the branch changed under `src/`, plus `batch_ingest.py` and the scripts, against `ed489d3` (never against main). The list and the sha256 manifest are in `docs/be2_ab6f744.sha256`, committed on the branch right after `ab6f744`.

**On the Mac**, pack and send the files:

```bash
cd ~/Desktop/SunnitAI-BE
git fetch origin && git diff --name-only ed489d3 ab6f744 -- src batch_ingest.py watcher.py scripts | grep -v '/test_' | grep -v '^scripts/fixtures/' | grep -v 'analisi_parallel.py$' > /tmp/be2_files.txt
diff <(cat /tmp/be2_files.txt) <(cut -c67- <(git show origin/ingest-rubrica-rule-b:docs/be2_ab6f744.sha256)) && echo "list matches the manifest"
mkdir -p /tmp/be2_pack/docs && git archive --format=tar ab6f744 $(cat /tmp/be2_files.txt) | tar -x -C /tmp/be2_pack
git show origin/ingest-rubrica-rule-b:docs/be2_ab6f744.sha256 > /tmp/be2_pack/docs/be2_ab6f744.sha256
tar -czf /tmp/be2_ab6f744.tgz -C /tmp/be2_pack . && scp /tmp/be2_ab6f744.tgz sunnit@185.199.24.31:~/
```

**On be2.** Install only when the queue is empty:

1. Check that no PDF is waiting in any watched folder.
2. Stop the daemons.
3. Back up the current files.
4. Unpack, check, compile.
5. Restart.

```bash
for u in sunnitai-ingest sunnitai-ingest-2 sunnitai-ingest-3; do systemctl show -p ActiveState,Environment $u | tr ' ' '\n' | grep -E 'ActiveState|BATCH_UPLOAD_DIR'; done
ls /opt/sunnitai-be/books_upload /opt/sunnitai-be/document_upload /opt/sunnitai-be/document_upload_3 2>/dev/null | grep -c '\.pdf$'   # must be 0
sudo systemctl stop sunnitai-ingest sunnitai-ingest-2 sunnitai-ingest-3
mkdir -p ~/be2_new && tar -xzf ~/be2_ab6f744.tgz -C ~/be2_new
cd /opt/sunnitai-be && sudo tar -czf ~/be2_before_ab6f744.tgz $(cd ~/be2_new && find . -type f ! -name '*.sha256' | sed 's|^\./||' | while read f; do [ -e "$f" ] && echo "$f"; done)
sudo cp -r ~/be2_new/. /opt/sunnitai-be/ && sudo rm -f /opt/sunnitai-be/docs/be2_ab6f744.sha256
cd /opt/sunnitai-be && sha256sum -c --quiet ~/be2_new/docs/be2_ab6f744.sha256 && echo "files OK"
sudo /opt/sunnitai-be/venv/bin/python3 -m py_compile batch_ingest.py $(cut -c67- ~/be2_new/docs/be2_ab6f744.sha256 | grep '\.py$') && echo compiles
sudo systemctl start sunnitai-ingest sunnitai-ingest-2 sunnitai-ingest-3
sleep 3; for u in sunnitai-ingest sunnitai-ingest-2 sunnitai-ingest-3; do echo "$u $(systemctl is-active $u)"; journalctl -u $u -n 1 --no-pager; done
```

Check the result:

- each daemon that was active before is `active` again;
- its last journal line is «Batch ingest daemon starting — watching …»;
- `sha256sum -c --quiet` printed nothing but «files OK».

To go back: `sudo systemctl stop …`, then `cd /opt/sunnitai-be && sudo tar -xzf ~/be2_before_ab6f744.tgz`, then `sudo systemctl start …`. Files the commit added are left in place; they are inert without the new code.

## 2. Load one new document with a given name

The name is the Document's name and the citation's key: it must equal the law's `archive_names` entry in V2's `data/corpus_expected.json`, character for character. For the 13 laws of 9 Dec, see V2's entries marked «79.19.40.8 (B1)».

Copy the PDF and its `.name` sidecar into the folder the daemon watches (`BATCH_UPLOAD_DIR`, printed above). Write the sidecar first. Bring the PDF in with `mv` from the same disk, never `scp` straight into the folder: the daemon could pick up a half-written file.

**On the Mac:**

```bash
scp ~/Desktop/missing_uploads/47_1948.pdf sunnit@185.199.24.31:~/
```

**On be2.** Check first: the parse (no graph, no model), then the dry run for what the ingest's same-title dedup would delete. Then load. The check writes nothing under `/opt/sunnitai-be`: its working files go to a temporary directory, deleted at the end, so it runs without `sudo` and beside a running ingest.

```bash
cd /opt/sunnitai-be
printf '%s' 'L. 47/1948 - Disposizioni sulla stampa' > ~/47_1948.name
mkdir -p ~/check && cp ~/47_1948.pdf ~/47_1948.name ~/check/
venv/bin/python scripts/check_article_completeness.py ~/check/47_1948.pdf; echo "exit $?"        # 0: every heading has its section
venv/bin/python scripts/delete_old_editions.py ~/check/47_1948.pdf                               # dry run: nothing should match
UP=/opt/sunnitai-be/books_upload                                                                  # the BATCH_UPLOAD_DIR printed in step 1
sudo cp ~/47_1948.name $UP/47_1948.name && sudo cp ~/47_1948.pdf $UP/.47_1948.part && sudo mv $UP/.47_1948.part $UP/47_1948.pdf
sudo tail -f /var/log/sunnitai-ingest.log | grep --line-buffered -E "47_1948|Disposizioni sulla stampa|DONE|FAILED"
```

When the log shows «DONE ✓ 'L. 47/1948 - Disposizioni sulla stampa'», the PDF and its sidecar have been deleted from the folder. A failure moves both to `BATCH_FAILED_DIR`.

## 3. Re-load one existing law so it replaces the old one

The same PDF bytes give the same Document id, and the ingest's dedup skips it, so the old sections would survive. Delete the old Document first, then load as in step 2.

Deleting the Document also drops every ruling's CITES edge into it, and its stored procedural facts. Before the delete, take V2's store export (`after_loading_a_law.md` step 0).

**On be2:**

```bash
cd /opt/sunnitai-be
mkdir -p ~/reload && cp ~/Codice\ Penale\ -\ 2026.pdf ~/reload/ && printf '%s' 'Codice Penale 2026' > ~/reload/Codice\ Penale\ -\ 2026.name
venv/bin/python scripts/check_article_completeness.py ~/reload/; echo "exit $?"
venv/bin/python scripts/inspect_document.py --doc "Codice Penale 2026" --export ~/reload/cp_before.jsonl     # a copy of every section
venv/bin/python scripts/delete_old_editions.py ~/reload/                                                     # DRY RUN: read it
venv/bin/python scripts/delete_old_editions.py ~/reload/ --write                                             # add --all-editions if the dry run refuses (loaded after 16 Oct)
venv/bin/python scripts/delete_old_editions.py ~/reload/                                                     # must now match nothing
```

Then load the PDF and its sidecar from `~/reload/` exactly as in step 2. Then run V2's `after_loading_a_law.md` steps 1 to 4: labelling check, full linker pass (not `--new-only`), penalties refresh, corpus health.
