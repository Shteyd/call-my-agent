# Caramel-2 inference

Unmodified reference implementation by [Cloudy](https://cloudy.so), distributed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE).

The [pinned release](https://huggingface.co/naklecha/caramel-2/tree/c9d3330b16626cbbf49339387c67386326aed792) ships a stand-alone Python module. Its SHA-256 is `d9950fcaf615df64dcf381fb87fc3a3ec9d662c6e0141121a87ee43009bae47b`. The phone imports this local copy only in the speech subprocess for an explicit English request. It downloads only verified data files at runtime.
