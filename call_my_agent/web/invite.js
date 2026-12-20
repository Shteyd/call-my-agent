export function invitation(code) {
  return 'Подключи эту сессию к телефону через MCP. Вызови claim_line с code "' +
    code + '". Сохрани line_key приватно. Вызови receive_message с wait_seconds=45. Перед долгим поиском один раз скажи, что проверяешь, через speak_progress. Ответь сразу одной короткой фразой через acknowledge_message с response и listen_seconds=45. Следующая реплика уже будет в next.text, используй next.message_id. При прощании передай end_call=true. При empty или hung_up закончи ожидание.';
}
