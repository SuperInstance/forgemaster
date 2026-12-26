# Changelog

## 0.2.0

- The server listens on this machine only by default. Another address needs `THOR_TOKEN`; clients send it as a bearer header. Body size and request time are limited. Permissive CORS is removed.
- `/verify` no longer reports claims as verified. It and `/compile` answer 501.
- The VM returns `Halted`, `Error` or `Timeout`. Unimplemented opcodes, underflow, bad jumps, non-finite values and a missing HALT are errors. There is an instruction limit, and `VmResult` has an `error` field.
- CALL returns to the next instruction.
- Sonar absorption follows Francois and Garrison (1982). The old numbers were wrong.
- The solver refuses instances it cannot judge, compares with a tolerance, checks all pairs for NotEqual, and has a search limit. `CspSolution` has an `error` field.
- The pipeline no longer turns a CSP spec into a program that only halts.
- A config file that does not load now stops the server.
- Licence is MIT, as the repository's LICENSE says.
