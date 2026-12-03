/**
 * Удаление тестовых строк из «03_База_знаний».
 *
 * Как использовать:
 * 1. Откройте таблицу «03_База_знаний» → Расширения → Apps Script.
 * 2. Вставьте этот код в файл Code.gs (замените содержимое).
 * 3. Запустите функцию checkTestRows — она только покажет найденные строки.
 * 4. Запустите deleteTestRows — удалит ТОЛЬКО строки с указанными ID.
 *
 * Скрипт не трогает заголовки (начинает со строки 2), не меняет колонки,
 * не создаёт листы и не удаляет другие строки.
 */

var TARGETS = [
  { sheet: '11_Реестр публикаций', column: 'publication_id', value: 'test-001' },
  { sheet: '12_Контент-планы', column: 'plan_id', value: 'plan-test-001' }
];

/** Показывает, какие строки будут удалены. */
function checkTestRows() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  TARGETS.forEach(function (target) {
    var sheet = ss.getSheetByName(target.sheet);
    if (!sheet) {
      Logger.log('Лист не найден: ' + target.sheet);
      return;
    }
    var headers = sheet.getRange(1, 1, 1, sheet.getLastColumn()).getValues()[0];
    var index = headers.indexOf(target.column);
    if (index === -1) {
      Logger.log('Колонка не найдена: ' + target.column + ' на листе ' + target.sheet);
      return;
    }
    var lastRow = sheet.getLastRow();
    var found = 0;
    for (var row = 2; row <= lastRow; row++) {
      var value = String(sheet.getRange(row, index + 1).getValue()).trim();
      if (value === target.value) {
        Logger.log('Найдено: ' + target.sheet + ', строка ' + row + ', ' + value);
        found++;
      }
    }
    if (found === 0) {
      Logger.log('Не найдено: ' + target.sheet + ' / ' + target.value);
    }
  });
}

/** Удаляет только целевые строки. Заголовки и другие строки не затрагиваются. */
function deleteTestRows() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  TARGETS.forEach(function (target) {
    var sheet = ss.getSheetByName(target.sheet);
    if (!sheet) {
      Logger.log('Лист не найден: ' + target.sheet);
      return;
    }
    var headers = sheet.getRange(1, 1, 1, sheet.getLastColumn()).getValues()[0];
    var index = headers.indexOf(target.column);
    if (index === -1) {
      Logger.log('Колонка не найдена: ' + target.column + ' на листе ' + target.sheet);
      return;
    }
    var lastRow = sheet.getLastRow();
    var removed = 0;
    // Идём снизу вверх, чтобы удаление не сдвигало проверяемые строки.
    for (var row = lastRow; row >= 2; row--) {
      var value = String(sheet.getRange(row, index + 1).getValue()).trim();
      if (value === target.value) {
        sheet.deleteRow(row);
        Logger.log('Удалена строка ' + row + ' на листе ' + target.sheet);
        removed++;
      }
    }
    Logger.log(target.sheet + ': удалено строк — ' + removed);
  });
}
