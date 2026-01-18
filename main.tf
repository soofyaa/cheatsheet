terraform {
  required_providers {
    yandex = {
      source = "yandex-cloud/yandex"
      version = "~> 0.65"
    }
    telegram = {
      source = "yi-jiayu/telegram"
      version = "0.3.1"
    }
  }

  required_version = ">= 0.13"
}

provider "yandex" {
  cloud_id  = var.cloud_id
  folder_id = var.folder_id
  zone      = "ru-central1-a"
  service_account_key_file = pathexpand("~/.yc-keys/key.json")
}

provider "telegram" {
  bot_token = var.tg_bot_key
}

data "yandex_iam_service_account" "bot_sa" {
  name = "telegram-bot-sa-vvot26"
}

resource "yandex_iam_service_account_static_access_key" "sa_key" {
  service_account_id = data.yandex_iam_service_account.bot_sa.id
  description        = "Static access key for Object Storage"
}

resource "yandex_storage_bucket" "bucket" {
  bucket     = "student-materials-vvot26"  # Явно прописано название
  folder_id  = var.folder_id
  access_key = yandex_iam_service_account_static_access_key.sa_key.access_key
  secret_key = yandex_iam_service_account_static_access_key.sa_key.secret_key

  versioning {
    enabled = true
  }
}

locals {
  instruction_content = file("${path.module}/instruction.txt")
}

resource "yandex_storage_object" "instruction" {
  bucket     = yandex_storage_bucket.bucket.bucket
  key        = "system_engineering_instruction.json"
  access_key = yandex_iam_service_account_static_access_key.sa_key.access_key
  secret_key = yandex_iam_service_account_static_access_key.sa_key.secret_key

  content = jsonencode({
    instruction = local.instruction_content
  })

  content_type = "application/json"
}

resource "yandex_function" "telegram_bot" {
  name               = "learning-assistant-vvot26"
  description        = "Telegram assistant for system software topics"
  runtime            = "python312"
  entrypoint         = "bot_code.handler"
  memory             = 256
  execution_timeout  = 30
  folder_id          = var.folder_id
  service_account_id = data.yandex_iam_service_account.bot_sa.id

  environment = {
    TELEGRAM_BOT_TOKEN = var.tg_bot_key
    YANDEX_GPT_API_KEY = var.yandex_gpt_api_key
    YANDEX_OCR_API_KEY = var.yandex_ocr_api_key
    YANDEX_ACCESS_KEY  = yandex_iam_service_account_static_access_key.sa_key.access_key
    YANDEX_SECRET_KEY  = yandex_iam_service_account_static_access_key.sa_key.secret_key
    STORAGE_BUCKET     = yandex_storage_bucket.bucket.bucket
    INSTRUCTION_FILE    = yandex_storage_object.instruction.key
    YANDEX_FOLDER_ID   = var.folder_id
    LOG_LEVEL          = "INFO"
  }

  content {
    zip_filename = "bot_code.zip"
  }

  depends_on = [
    yandex_storage_object.instruction
  ]
  user_hash = "2"
}

resource "yandex_function_iam_binding" "function_invoker" {
  function_id = yandex_function.telegram_bot.id
  role        = "functions.functionInvoker"

  members = [
    "system:allUsers",
  ]
}

resource "telegram_bot_webhook" "webhook" {
  url = "https://functions.yandexcloud.net/${yandex_function.telegram_bot.id}"

  depends_on = [
    yandex_function_iam_binding.function_invoker
  ]
}

output "function_id" {
  value = yandex_function.telegram_bot.id
}

output "function_url" {
  value = "https://functions.yandexcloud.net/${yandex_function.telegram_bot.id}"
}

output "storage_bucket" {
  value = yandex_storage_bucket.bucket.bucket
}

output "webhook_url" {
  value = telegram_bot_webhook.webhook.url
}