import os
import json
import logging
import asyncio
import tempfile
import httpx
import requests
import boto3
import base64
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Глобальные переменные
telegram_app = None
processed_media_groups = {}


# ========== УТИЛИТЫ ДЛЯ РАБОТЫ С ХРАНИЛИЩЕМ И API ==========

def get_learning_guidelines():
    """Получение обучающих материалов из облачного хранилища"""
    try:
        storage_name = os.environ['STORAGE_BUCKET']
        document_key = os.environ['INSTRUCTION_FILE']

        session = boto3.session.Session()
        s3 = session.client(
            service_name='s3',
            endpoint_url='https://storage.yandexcloud.net',
            aws_access_key_id=os.environ['YANDEX_ACCESS_KEY'],
            aws_secret_access_key=os.environ['YANDEX_SECRET_KEY']
        )

        response = s3.get_object(Bucket=storage_name, Key=document_key)
        guideline_data = json.loads(response['Body'].read().decode('utf-8'))

        return guideline_data.get('instruction',
                                  "Проанализируй следующий учебный запрос по системному программному обеспечению:")

    except Exception as e:
        logger.error(f"Ошибка при получении учебных материалов: {e}")
        return "Проанализируй следующий учебный запрос по системному программному обеспечению:"


def evaluate_query(message):
    """Оценка запроса и подготовка ответа с помощью YandexGPT"""
    try:
        guidelines = get_learning_guidelines()

        api_url = 'https://llm.api.cloud.yandex.net/foundationModels/v1/completion'
        headers = {
            'Authorization': f'Api-Key {os.environ["YANDEX_GPT_API_KEY"]}',
            'Content-Type': 'application/json'
        }

        request_data = {
            'modelUri': f'gpt://{os.environ["YANDEX_FOLDER_ID"]}/yandexgpt/latest',
            'completionOptions': {
                'temperature': 0.3,
                'maxTokens': 1500
            },
            'messages': [
                {
                    'role': 'system',
                    'text': guidelines
                },
                {
                    'role': 'user',
                    'text': message
                }
            ]
        }

        logger.info(f"Отправка запроса на анализ: {message[:100]}...")
        response = requests.post(api_url, json=request_data, headers=headers)
        response.raise_for_status()

        if response.status_code == 200:
            result = response.json()
            if 'result' in result and 'alternatives' in result['result']:
                ai_response = result['result']['alternatives'][0]['message']['text'].strip()
                logger.info(f"Получен ответ от модели: {ai_response[:100]}...")

                # Проверяем, является ли запрос учебным
                if ai_response.upper() == "UNRELATED_QUERY" or "UNRELATED_QUERY" in ai_response.upper():
                    return "UNRELATED_QUERY"
                else:
                    return ai_response

        logger.error(f"Неожиданный ответ от YandexGPT: {response.text}")
        return None

    except Exception as e:
        logger.error(f"Ошибка при оценке запроса: {e}")
        return None


def extract_text_from_image_response(vision_data):
    """Извлечение текста из ответа Vision API"""
    try:
        extracted_text = []

        if ('results' in vision_data and
                len(vision_data['results']) > 0 and
                'results' in vision_data['results'][0] and
                len(vision_data['results'][0]['results']) > 0 and
                'textDetection' in vision_data['results'][0]['results'][0] and
                'pages' in vision_data['results'][0]['results'][0]['textDetection']):

            pages = vision_data['results'][0]['results'][0]['textDetection']['pages']

            for page in pages:
                if 'blocks' in page:
                    for block in page['blocks']:
                        if 'lines' in block:
                            for line in block['lines']:
                                line_content = ""
                                if 'words' in line:
                                    for word in line['words']:
                                        if 'text' in word:
                                            line_content += word['text'] + " "
                                if line_content.strip():
                                    extracted_text.append(line_content.strip())

        full_text = "\n".join(extracted_text)
        return full_text if full_text.strip() else None

    except Exception as e:
        logger.error(f"Ошибка извлечения текста: {e}")
        return None


def process_image_with_ocr(image_path):
    """Обработка изображения через Yandex Vision OCR"""
    try:
        with open(image_path, 'rb') as img_file:
            image_content = img_file.read()

        encoded_image = base64.b64encode(image_content).decode('utf-8')

        vision_url = 'https://vision.api.cloud.yandex.net/vision/v1/batchAnalyze'
        headers = {
            'Authorization': f'Api-Key {os.environ["YANDEX_OCR_API_KEY"]}',
            'Content-Type': 'application/json'
        }

        request_body = {
            'folderId': os.environ['YANDEX_FOLDER_ID'],
            'analyze_specs': [{
                'content': encoded_image,
                'features': [{
                    'type': 'TEXT_DETECTION',
                    'text_detection_config': {
                        'language_codes': ['ru', 'en']
                    }
                }]
            }]
        }

        logger.info("Отправка запроса в Yandex Vision API")
        response = requests.post(vision_url, json=request_body, headers=headers)
        response.raise_for_status()

        vision_result = response.json()
        logger.info("Получен ответ от Vision API")

        extracted_text = extract_text_from_image_response(vision_result)

        if extracted_text:
            logger.info(f"Извлеченный текст: {extracted_text[:100]}...")
            return extracted_text
        else:
            logger.error("Текст не найден в изображении")
            return None

    except Exception as e:
        logger.error(f"Ошибка OCR: {str(e)}")
        return None


# ========== ОБРАБОТЧИКИ TELEGRAM ==========

async def setup_telegram_app():
    """Инициализация Telegram приложения"""
    global telegram_app
    try:
        bot_token = os.environ['TELEGRAM_BOT_TOKEN']
        telegram_app = Application.builder().token(bot_token).build()

        # Регистрация обработчиков
        telegram_app.add_handler(CommandHandler('start', handle_start))
        telegram_app.add_handler(CommandHandler('help', handle_help))
        telegram_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_message))
        telegram_app.add_handler(MessageHandler(filters.PHOTO, handle_image_message))
        telegram_app.add_handler(MessageHandler(~(filters.TEXT | filters.PHOTO), handle_unsupported_message))

        await telegram_app.initialize()
        await telegram_app.start()
        logger.info("Telegram приложение успешно инициализировано")

    except Exception as e:
        logger.error(f"Ошибка инициализации Telegram: {e}")
        raise


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка команды /start"""
    try:
        welcome_message = (
            "Привет! Я ваш виртуальный помощник по системному программному обеспечению.\n\n"
            "Я могу помочь разобраться в сложных темах, связанных с организацией вычислительных систем, "
            "управлением памятью, процессами и файловыми системами.\n\n"
            "Просто отправьте мне учебный вопрос - текстом или фотографией."
        )
        await update.message.reply_text(welcome_message)
    except Exception as e:
        logger.error(f"Ошибка в команде /start: {e}")


async def handle_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка команды /help"""
    try:
        help_text = (
            "📚 **Как использовать помощника:**\n\n"
            "• Отправьте текстовое сообщение с учебным вопросом по системному ПО\n"
            "• Или отправьте фотографию с текстом вопроса\n"
            "• Я проанализирую запрос и подготовлю развернутый ответ\n\n"
            "📖 **Основные темы, по которым я могу помочь:**\n"
            "• Управление памятью и ресурсами\n"
            "• Планирование и синхронизация процессов\n"
            "• Файловые системы и структуры данных\n"
            "• Архитектура вычислительных систем\n"
            "• Ввод-вывод и взаимодействие с аппаратурой"
        )
        await update.message.reply_text(help_text, parse_mode='Markdown')
    except Exception as e:
        logger.error(f"Ошибка в команде /help: {e}")


async def handle_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка текстовых сообщений"""
    try:
        user_text = update.message.text
        logger.info(f"Получен текст: {user_text}")

        analysis_result = evaluate_query(user_text)

        if analysis_result == "UNRELATED_QUERY":
            await update.message.reply_text(
                "❌ **Данный запрос не относится к учебной тематике**\n\n"
                "Пожалуйста, задайте вопрос по одной из следующих тем:\n"
                "• Системное программное обеспечение\n"
                "• Организация вычислительных систем\n"
                "• Управление ресурсами и процессами\n"
                "• Файловые системы и память",
                parse_mode='Markdown'
            )
        elif analysis_result:
            await update.message.reply_text(analysis_result)
        else:
            await update.message.reply_text(
                "⚠️ **Не удалось обработать запрос**\n"
                "Попробуйте переформулировать вопрос или обратитесь позже."
            )

    except Exception as e:
        logger.error(f"Ошибка обработки текста: {e}")
        await update.message.reply_text("Произошла ошибка при обработке вашего сообщения.")


async def handle_image_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка фотографий"""
    try:
        # Проверка групповых медиа
        if update.message.media_group_id:
            media_group = update.message.media_group_id
            if media_group in processed_media_groups:
                return
            processed_media_groups[media_group] = True
            asyncio.create_task(cleanup_media_group(media_group))
            await update.message.reply_text("⚠️ Поддерживается обработка только одного изображения за раз.")
            return

        photos = update.message.photo
        if not photos:
            await update.message.reply_text("Не удалось получить изображение.")
            return

        await update.message.reply_text("🔄 Обрабатываю изображение...")

        # Выбираем фото наилучшего качества
        best_photo = max(photos, key=lambda p: p.file_size)
        file = await best_photo.get_file()
        file_url = file.file_path

        async with httpx.AsyncClient() as client:
            response = await client.get(file_url)
            if response.status_code == 200:
                with tempfile.NamedTemporaryFile(delete=False, suffix='.jpg') as temp_file:
                    temp_file.write(response.content)
                    temp_path = temp_file.name

                try:
                    extracted_text = process_image_with_ocr(temp_path)
                    if extracted_text:
                        logger.info(f"Текст из изображения: {extracted_text[:100]}...")
                        query_result = evaluate_query(extracted_text)

                        if query_result == "UNRELATED_QUERY":
                            await update.message.reply_text(
                                "❌ **На изображении не обнаружен учебный вопрос**\n\n"
                                "Пожалуйста, отправьте изображение с текстом вопроса по системному ПО."
                            )
                        elif query_result:
                            await update.message.reply_text(query_result)
                        else:
                            await update.message.reply_text(
                                "⚠️ **Не удалось проанализировать вопрос с изображения**\n"
                                "Попробуйте отправить более четкое фото или текстовый вариант."
                            )
                    else:
                        await update.message.reply_text(
                            "❌ **Не удалось распознать текст на изображении**\n"
                            "Убедитесь, что текст четко виден и хорошо освещен."
                        )

                except Exception as ocr_error:
                    logger.error(f"Ошибка OCR: {ocr_error}")
                    await update.message.reply_text("Ошибка при обработке изображения.")

                finally:
                    if os.path.exists(temp_path):
                        os.unlink(temp_path)
            else:
                await update.message.reply_text("Ошибка загрузки изображения.")

    except Exception as e:
        logger.error(f"Ошибка обработки фото: {e}")
        await update.message.reply_text("Произошла ошибка при обработке изображения.")


async def cleanup_media_group(media_id):
    """Очистка информации о группе медиа"""
    await asyncio.sleep(60)
    if media_id in processed_media_groups:
        del processed_media_groups[media_id]
        logger.info(f"Очищена группа медиа: {media_id}")


async def handle_unsupported_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка неподдерживаемых типов сообщений"""
    try:
        await update.message.reply_text(
            "⚠️ **Данный тип сообщения не поддерживается**\n\n"
            "Я могу обрабатывать только:\n"
            "• Текстовые сообщения с учебными вопросами\n"
            "• Фотографии с текстом вопросов"
        )
    except Exception as e:
        logger.error(f"Ошибка обработки неподдерживаемого сообщения: {e}")


# ========== ОСНОВНОЙ ОБРАБОТЧИК ФУНКЦИИ ==========

async def process_telegram_update(update_data):
    """Обработка обновления от Telegram"""
    global telegram_app
    if telegram_app is None:
        await setup_telegram_app()

    update = Update.de_json(update_data, telegram_app.bot)
    await telegram_app.process_update(update)


async def handler(event, context):
    """Основной обработчик облачной функции"""
    try:
        global telegram_app
        if telegram_app is None:
            await setup_telegram_app()

        request_body = json.loads(event['body'])
        logger.info("Получено обновление от Telegram")

        await process_telegram_update(request_body)

        return {
            'statusCode': 200,
            'body': 'OK'
        }

    except Exception as e:
        logger.error(f"Ошибка в обработчике: {e}")
        return {
            'statusCode': 500,
            'body': 'Internal Server Error'
        }