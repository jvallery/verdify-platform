  // Verdify heap readback, main loop only. ESPHome 2026.11.1 keeps one contiguous
  // length-prefixed backlog; allocated counts its retained storage (the sent prefix
  // included), pending the unsent payload bytes without the length prefixes.
  uint8_t count() const { return this->count_; }
  size_t allocated_bytes() const { return this->buf_.capacity(); }
  size_t pending_bytes() const { return this->buf_.size() - this->head_ - LEN_PREFIX * this->count_; }
