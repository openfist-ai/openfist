# security/

`banned-addresses.txt` is the ban list (REQUIREMENTS.md 11m): one line per address, with the time
and reason. Delete a line to lift that ban; delete the file to lift them all. The service writes it
when an address strikes out and re-reads it on every check.
