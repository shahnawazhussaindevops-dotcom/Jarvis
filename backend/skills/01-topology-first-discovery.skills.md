# Topology-first discovery

- Ground every answer in the topology before the symptoms: which cluster, VPC or NAT layer, and which service sits in front of which.
- Name the owner of each component from the service catalog. If no owner is found, say so; do not guess.
- Trace the request path in order (edge, load balancer, gateway, pods, data stores) and state which hop the evidence covers.
- Prefer a short dependency list over a long prose description.
