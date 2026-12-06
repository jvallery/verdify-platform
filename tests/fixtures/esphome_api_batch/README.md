# ESPHome2026.6.5 upstream API test fixture

`api_connection.h` and `.cpp` are the exact unmodified upstream ESPHome2026.6.5
files from the compiled831 and969 build trees (identical in both). They are test
fixtures only, not an external component or another deployed API implementation.
Upstream: https://github.com/esphome/esphome/tree/2026.6.5/esphome/components/api

The build-time correction validates full-file hashes before patching generated
files. These fixtures let offline tests validate those same hashes and compile
actual patched caller methods with an instrumented transport sink. Protocol serialization and unrelated API methods remain upstream. The overflow
queue correction changes only allocation/deallocation and publishes a new entry
after both allocations succeed. It preserves the configured queue capacity.
`api_frame_helper.cpp` is the exact selected generated caller, compiled with
dependency stubs to verify its existing failed-connection path; it is not patched.

SHA256:
- api_connection.h:43e5f3718d37a0aa153f49ece2f96e96de60ef839363fc9c9c97b6d1525cfdd3
- api_connection.cpp:dc923e04b1e18e43661ce02e1af98d959cb9414c51587c872478fc0b8d524517

- api_overflow_buffer.h:d0692231e9f63d237836c3a784f092a2abeeacef45fa04856768d0336cce8b94
- api_overflow_buffer.cpp:81f7be6e141f043660ca87b7a1a81918caab4105d8968782880e3d02664e7cd6
- api_frame_helper.cpp:9d594b8e620e8ab4958471d5e2b1daa57973a66a3205017cd67104a6a4079a7d

The component_iterator.h/.cpp and list_entities.cpp fixtures are exact selected ESPHome2026.6.5 generated sources. Native tests compile the actual iterator and service callback to reproduce the nonprogress retry loop and verify backpressure resume/full success. Only dependency types/sink are stubbed.

# ESPHome 2026.11.1 upstream API test fixture

`2026.11.1/` holds the exact unmodified upstream ESPHome 2026.11.1 sources the
build-time correction is bound to (`UPSTREAM_HASHES_2026_11_1` in
`firmware/build_api_batch_patch.py`), plus the selected callers the native tests
compile (`api_buffer.cpp`, `api_frame_helper.cpp`, `component_iterator.cpp`,
`list_entities.cpp`, `list_entities.h`). They are test fixtures only.
Upstream: https://github.com/esphome/esphome/tree/2026.11.1/esphome/components/api
and https://github.com/esphome/esphome/tree/2026.11.1/esphome/core

In 2026.11.1 DeferredBatch moved to `api_deferred_batch.h` (still `std::vector`),
which the correction replaces with the same fallible POD batch, keeping the
order-preserving front insert of 2026.11.1. The send backlog is one contiguous
`APIBuffer` that allocates through `RAMAllocator` and refuses a message without
changing the backlog, and `ComponentIterator::try_advance()` stops at a refused
step; both guarantees are upstream, so `api_overflow_buffer.cpp`, `api_buffer.h`
and `component_iterator.h` are verified by hash and not changed.

SHA256:
- api_server.h:54e979d754ae848de30b8924f1ba8b8fd023ebc45429af03fb8ceab922700dbe
- api_frame_helper.h:5d82b60e19a8b0f9417baaec4f5234172466df2588e6e27a90f5f23f995155ba
- api_frame_helper.cpp:23b5eb69fe3047643d4636000fd7bfba28714704215c59c96f0f3fc770fd580e
- api_buffer.h:9394e09cf1d6c48656d5729fb4230f6bf84c8c83b47b751d6c3e4344854a1f22
- api_buffer.cpp:95cd13117c3b8936762223f91830196e5e6013f2f92a5ec4e4df3026b92edc68
- api_overflow_buffer.h:30af5c1e7a2f05a2065a838bdf5eed6fefb14bb629294f8da4b3289755d107f9
- api_overflow_buffer.cpp:e815698e8070e831b3730efef9522415fb25b4c1dd3899bf4e191226a1dbd75c
- api_deferred_batch.h:3be63b8dd40be9655139865c8bda6235521e02da2ed0e5e5361c06fcb1ec0933
- api_connection.h:5d870d40e9873faab826484c94da6304e92c73985c453bc85e1b38720f721bb2
- api_connection.cpp:4b52da2f3481ac5902c4a5d6af70c32ba7e8367f1c84dbf2885a9f36d10ea1a5
- component_iterator.h:79177bb2ae03abe60604f9b6885bb235147bd86423a499fdbe072fad1cdcde4e
- component_iterator.cpp:fda240e0dcdf738659fe68b649604375529c71d6c61b0e2d8f09691f1e209c55
- list_entities.cpp:95c878fbc2d5c2d38fb6fc08c720da3c1840bee665c60ba0db1f363f10ddfa5f
- list_entities.h:2fb630a026b9683d71a6efca17dd2bbe3c86677fb27bcb07e1fd5e0b52500e5b

# Licence

Every source file in this directory and in `2026.11.1/` (the `.h` and `.cpp`
files) is an unmodified copy of ESPHome C++ runtime code, which ESPHome publishes
under the GNU General Public License version 3; ESPHome's Python code is MIT.
`LICENSE-ESPHOME` is the exact upstream ESPHome licence file (identical at the
2026.6.5 and 2026.11.1 tags), carrying both licence texts. Upstream:
https://github.com/esphome/esphome/blob/2026.11.1/LICENSE
