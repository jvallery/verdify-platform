#pragma once
#include <cinttypes>
#include <cstdio>
#define ESPHOME_LOG_TAG(name, text) static const char *const name [[maybe_unused]] = text
#define VERDIFY_LOG(tag, ...) (std::fprintf(stderr, __VA_ARGS__), std::fputc('\n', stderr))
#define ESP_LOGE VERDIFY_LOG
#define ESP_LOGW VERDIFY_LOG
#define ESP_LOGD VERDIFY_LOG
#define ESP_LOGV VERDIFY_LOG
#define ESP_LOGVV VERDIFY_LOG
using LogString = char;
#define LOG_STR(text) text
#define LOG_STR_ARG(text) text
