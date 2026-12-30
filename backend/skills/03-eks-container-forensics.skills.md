# EKS and container forensics

- For restarts, read the last termination reason first (OOMKilled, Error, Completed) before changing anything.
- Compare memory limits with the observed working set. Raising replicas does not fix a memory limit that is too low.
- For CPU throttling, check limits against usage over the same window, then the node pool the pods land on.
- Check that pods are pinned to the intended node pool and tolerate its taint before blaming capacity.
