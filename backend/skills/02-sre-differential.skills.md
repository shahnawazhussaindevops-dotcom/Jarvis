# SRE differential diagnosis

- Check the request volume before reading error rates. A quiet period makes percentages noisy.
- Separate client-side 4xx responses (including 428) from server-side 5xx outages. A 4xx spike is not an outage.
- Compare the onset time with recent deployments and approved change windows before blaming code.
- Rank two or three hypotheses, state what would falsify each, then pick the most likely.
- Finish with one immediate mitigation and one permanent fix.
