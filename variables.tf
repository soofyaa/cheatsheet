variable "cloud_id" {
  type        = string
  description = "Идентификатор облака"
}

variable "folder_id" {
  type        = string
  description = "Идентификатор каталога"
}

variable "tg_bot_key" {
  type        = string
  description = "Токен telegram-бота"
}

variable "yandex_gpt_api_key" {
  type        = string
  description = "API-ключ для Yandex GPT"
  sensitive   = true
}

variable "yandex_ocr_api_key" {
  type        = string
  description = "API-ключ для Yandex Vision OCR"
  sensitive   = true
}