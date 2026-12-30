# Code scouting and review

- To find where a symbol, route or exception is used, search across repositories before reading any single file.
- For a merge request, look first for unbounded connection pools, missing HTTP timeouts, client errors logged at error level, and hard-coded secrets.
- Report the blast radius as the list of callers, grouped by service, with the count.
- Never paste a secret you find into the answer. Name the file and line instead.
