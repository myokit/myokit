# Axon test files

The original files `abf-v1.abf` and `abf-v2.abf` were recorded by MC in
Maastricht (both using CHO cells) in 2014 and 2016, using a 200B for the v2
file and a 1D for the v1 file.

The file `abf-protocol.pro` contains no data: this is a protocol-only file.

In December 2026, the files were opened in clampex and exported to

- `abf-v1-float.abf`. Version of `abf-v1.abf` using float representation for 
  storage, while the other two use 16-bit ints.
- `abf-v1.atf`. Text version of `abf-v1.abf`.
- `abf-v2.atf`. Text version of `abf-v2.abf`.

