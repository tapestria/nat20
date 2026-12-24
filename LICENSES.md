# Licensing

Doomring, the 5e rules engine for Python, is **split-licensed**. Which license applies depends on what you are using.

| What | License | File |
|---|---|---|
| Engine code, examples, tooling, docs | **MIT** | [`LICENSE`](LICENSE) |
| The SRD 5.2 dataset (`packages/dnd5e-srd-data`) | **CC-BY-4.0** | [`packages/dnd5e-srd-data/LICENSE`](packages/dnd5e-srd-data/LICENSE) |
| The entry vectors of `glitnir-mcp` (`entry_vectors.npz`), computed from that dataset | **CC-BY-4.0** | [`packages/dnd5e-srd-data/LICENSE`](packages/dnd5e-srd-data/LICENSE) |
| The models behind `glitnir-mcp`'s search by meaning, which this repository doesn't contain | **Apache-2.0** | [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) |

The root [`LICENSE`](LICENSE) is the MIT license covering this repository's
**code**. It does **not** cover the rules content under
`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/`, which is
Creative Commons Attribution 4.0 International and carries its own attribution
requirements.

The two models are downloaded from Hugging Face only when someone asks for them:
[MongoDB/mdbr-leaf-ir](https://huggingface.co/MongoDB/mdbr-leaf-ir) reads the searches on a server
(`glitnir-mcp --fetch-model`), and
[Snowflake/snowflake-arctic-embed-m-v1.5](https://huggingface.co/Snowflake/snowflake-arctic-embed-m-v1.5)
made the entry vectors (`make vectors`). If you pass a model file on, in a container image for
example, its Apache-2.0 license goes with it.

If you redistribute the dataset — or anything derived from it — you must keep
the attribution chain intact. See [`NOTICE`](NOTICE) for the consolidated
attribution:

> System Reference Document 5.1, 5.2 and 5.2.1 © Wizards of the Coast LLC, licensed
> under CC-BY-4.0. Portions derived from the Foundry VTT dnd5e system
> (CC-BY-4.0), cross-checked against open5e (CC-BY-4.0) and 5e-bits/5e-database
> (MIT).

Doomring is an independent, unofficial project and is **not affiliated with or
endorsed by Wizards of the Coast**.
