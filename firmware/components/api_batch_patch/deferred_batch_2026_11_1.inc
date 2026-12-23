// Generic batching mechanism for both state updates and entity info.
// Verdify: fallible POD storage. An allocation failure must disconnect this API
// peer, never enter the disabled C++ exception allocator and reboot the controller.
struct DeferredBatch {
  // Sentinel value for unused aux_data_index
  static constexpr uint8_t AUX_DATA_UNUSED = std::numeric_limits<uint8_t>::max();

  struct BatchItem {
    EntityBase *entity;                       // 4 bytes - Entity pointer
    uint16_t message_type;                    // 2 bytes - Message type for protocol and dispatch
    uint8_t estimated_size;                   // 1 byte - Estimated message size (max 255 bytes)
    uint8_t aux_data_index{AUX_DATA_UNUSED};  // 1 byte - For events: index into entity's event_types
  };
  static_assert(std::is_trivially_copyable<BatchItem>::value);
  static constexpr size_t MAX_ITEMS = std::numeric_limits<size_t>::max() / sizeof(BatchItem);

  BatchItem *items{nullptr};
  size_t item_count{0};
  size_t capacity{0};
  uint32_t batch_start_time{0};

  DeferredBatch() = default;
  DeferredBatch(const DeferredBatch &) = delete;
  DeferredBatch &operator=(const DeferredBatch &) = delete;
  ~DeferredBatch() { ::free(items); }

  // Geometric growth preserves the existing legitimate burst capacity. There
  // is no new entity-count cap. Check both count and byte arithmetic before
  // realloc; failure leaves the original pending buffer untouched.
  bool append_(BatchItem item) {
    if (item_count == MAX_ITEMS)
      return false;
    if (item_count == capacity) {
      const size_t next = capacity == 0 ? 1 : (capacity > MAX_ITEMS / 2 ? MAX_ITEMS : capacity * 2);
      auto *grown = static_cast<BatchItem *>(::realloc(items, next * sizeof(BatchItem)));
      if (grown == nullptr)
        return false;
      items = grown;
      capacity = next;
    }
    items[item_count++] = item;
    return true;
  }

  // O(n) scan but optimized for RAM over performance
  bool contains(EntityBase *entity, uint16_t message_type) const {
    for (size_t i = 0; i < item_count; ++i) {
      if (items[i].entity == entity && items[i].message_type == message_type)
        return true;
    }
    return false;
  }

  // Add item to the batch (with deduplication). False only when it could not be
  // queued; a duplicate is already queued and succeeds without allocating.
  bool add_item(EntityBase *entity, uint16_t message_type, uint8_t estimated_size,
                uint8_t aux_data_index = AUX_DATA_UNUSED) {
    // Skip deduplication for events - they are edge-triggered, every occurrence matters
#ifdef USE_EVENT
    if (message_type != EventResponse::MESSAGE_TYPE)
#endif
    {
      if (this->contains(entity, message_type))
        return true;  // Already queued
    }
    return append_({entity, message_type, estimated_size, aux_data_index});
  }
  // Add item to the front of the batch (for high priority messages like ping).
  // Shift rather than swap, so the queued items keep their order (two events of one entity must not swap).
  bool add_item_front(EntityBase *entity, uint16_t message_type, uint8_t estimated_size) {
    if (!append_({entity, message_type, estimated_size, AUX_DATA_UNUSED}))
      return false;
    if (item_count > 1) {
      ::memmove(items + 1, items, (item_count - 1) * sizeof(BatchItem));
      items[0] = {entity, message_type, estimated_size, AUX_DATA_UNUSED};
    }
    return true;
  }

  // Clear all items
  void clear() {
    item_count = 0;
    batch_start_time = 0;
  }

  // Remove processed items from the front — noinline to keep memmove out of warm callers
  void remove_front(size_t count) __attribute__((noinline)) {
    item_count -= count;
    if (item_count != 0)
      ::memmove(items, items + count, item_count * sizeof(BatchItem));
  }

  bool empty() const { return item_count == 0; }
  size_t size() const { return item_count; }
  const BatchItem &operator[](size_t index) const { return items[index]; }

  // Release excess capacity - only releases if items already empty
  void release_buffer() {
    if (empty()) {
      ::free(items);
      items = nullptr;
      capacity = 0;
    }
  }
};
