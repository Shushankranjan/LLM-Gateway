`models.yaml` maps aliases to provider model names and input/output USD prices per million tokens. It uses JSON syntax (a YAML subset) so the gateway needs no YAML parser dependency.

The checked-in prices are synthetic mock prices, not real provider pricing. Both primary and backup prices are included so reservations use the more expensive provider. Each attempt sends the selected provider's model mapping upstream and reconciles usage at that provider's price.
