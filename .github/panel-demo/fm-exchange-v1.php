<?php
declare(strict_types=1);

// Demo on panel.floorstock.by. No URL lookup, credentials, queue or transport.
const FM_ORIGIN = 'https://fm.floorstock.by';
const PANEL_ORIGIN = 'https://panel.floorstock.by';
const BODY_LIMIT = 65536;
const ONE_C_OPERATIONS = [
    'check_user_phone'      => ['method' => 'GET',  'route' => 'ONE_C_AUTH_URL'],
    'search'                => ['method' => 'GET',  'route' => 'ONE_C_SEARCH_URL'],
    'get_company_info_link' => ['method' => 'GET',  'route' => 'ONE_C_CONTACTS_URL'],
    'order'                 => ['method' => 'POST', 'route' => 'ONE_C_ORDER_URL'],
];

// Ephemeral dry run. The browser and the session receive only the packet count.
function warehousePackets(array $items): array
{
    $packets = [];
    foreach ($items as $item) {
        $warehouse = $item['warehouse'];
        $packets[$warehouse] ??= ONE_C_OPERATIONS['order'] + ['body' => [
            'warehouse_name' => $warehouse, 'phone' => '', 'comment' => '', 'items' => [],
        ]];
        $packets[$warehouse]['body']['items'][] = ['code' => $item['sku'], 'count' => $item['qty']];
    }
    return array_values($packets);
}

function reject(int $code, string $message): never
{
    if (session_status() === PHP_SESSION_ACTIVE) {
        session_abort();
    }
    http_response_code($code);
    echo json_encode(['ok' => false, 'error' => $message], JSON_UNESCAPED_UNICODE);
    exit;
}

// Reject extra fields, including personal details and free-form comments.
function fields(mixed $value, array $keys): void
{
    if (!$value instanceof stdClass || count((array)$value) !== count($keys)
        || array_diff($keys, array_keys((array)$value))) {
        reject(422, 'Проверьте состав полей запроса.');
    }
}

function label(mixed $value, int $maxBytes): string
{
    if (!is_string($value) || strlen($value) > $maxBytes
        || !preg_match('/\S/u', $value) || preg_match('/[\p{Cc}<>]/u', $value)) {
        reject(422, 'Проверьте текстовые поля заказа.');
    }
    return trim($value);
}

function isoDate(mixed $input): string
{
    if (!is_string($input) || !preg_match(
        '/^\d{4}-\d{2}-\d{2}(?:T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,6})?(?:Z|[+-](?:0\d|1[0-4]):[0-5]\d))?$/D',
        $input
    )) {
        reject(422, 'Проверьте дату заказа.');
    }
    [$year, $month, $day] = explode('-', substr($input, 0, 10));
    if (!checkdate((int)$month, (int)$day, (int)$year)) {
        reject(422, 'Проверьте дату заказа.');
    }
    $utc = new DateTimeZone('UTC');
    $date = new DateTimeImmutable($input, $utc);
    return $date->setTimezone($utc)->format('Y-m-d\TH:i:s.v\Z');
}

function validateOrder(mixed $order): array
{
    fields($order, ['id', 'shop', 'createdAt', 'items']);
    if (!is_array($order->items) || !$order->items || count($order->items) > 100) {
        reject(422, 'В заказе должно быть от 1 до 100 позиций.');
    }
    $items = [];
    foreach ($order->items as $item) {
        fields($item, ['sku', 'name', 'warehouse', 'qty', 'unit']);
        $qty = $item->qty;
        if ((!is_int($qty) && !is_float($qty)) || !is_finite($qty)
            || $qty <= 0 || $qty > 1000000000 || round($qty, 6) != $qty) {
            reject(422, 'Укажите положительное количество с точностью до 6 знаков после запятой.');
        }
        $items[] = [
            'sku' => label($item->sku, 128),
            'name' => label($item->name, 1024),
            'warehouse' => label($item->warehouse, 256),
            'qty' => (float)$qty,
            'unit' => label($item->unit, 48),
        ];
    }
    return [
        'id' => label($order->id, 128),
        'shop' => label($order->shop, 256),
        'createdAt' => isoDate($order->createdAt),
        'status' => 'new',
        'items' => $items,
        'warehousePackets' => count(warehousePackets($items)),
    ];
}

function handleExchange(): void
{
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-store, private, max-age=0');
    header('Vary: Origin');
    header('X-Content-Type-Options: nosniff');
    $origin = $_SERVER['HTTP_ORIGIN'] ?? '';
    if (!in_array($origin, [FM_ORIGIN, PANEL_ORIGIN], true)) {
        reject(403, 'Источник запроса запрещён.');
    }
    header('Access-Control-Allow-Origin: ' . $origin);
    header('Access-Control-Allow-Credentials: true');
    if ($_SERVER['REQUEST_METHOD'] === 'OPTIONS') {
        header('Access-Control-Allow-Methods: POST');
        header('Access-Control-Allow-Headers: Content-Type');
        http_response_code(204);
        return;
    }
    if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
        header('Allow: POST, OPTIONS');
        reject(405, 'Используйте POST.');
    }
    $mime = explode(';', $_SERVER['CONTENT_TYPE'] ?? '', 2)[0];
    if (strtolower(trim($mime)) !== 'application/json') {
        reject(415, 'Ожидается запрос в формате JSON.');
    }
    if (($_SERVER['CONTENT_LENGTH'] ?? 0) > BODY_LIMIT) {
        reject(413, 'Запрос слишком большой.');
    }
    $raw = file_get_contents('php://input', false, null, 0, BODY_LIMIT + 1);
    if ($raw === false || strlen($raw) > BODY_LIMIT) {
        reject(413, 'Не удалось прочитать запрос целиком.');
    }
    try {
        $request = json_decode($raw, false, 12, JSON_THROW_ON_ERROR);
    } catch (JsonException) {
        reject(400, 'Некорректный JSON.');
    }
    $action = $request->action ?? null;
    $keys = match ($action) {
        'list' => ['action'],
        'create' => ['action', 'order'],
        'advance' => ['action', 'id', 'status'],
        'cancel' => ['action', 'id'],
        default => reject(400, 'Неизвестное действие.'),
    };
    if ($action !== 'list' && $origin !== ($action === 'advance' ? PANEL_ORIGIN : FM_ORIGIN)) {
        reject(403, 'Действие недоступно для этого сайта.');
    }
    fields($request, $keys);
    $order = $action === 'create' ? validateOrder($request->order) : null;
    if ($action === 'advance' && !in_array($request->status, ['accepted', 'ready'], true)) {
        reject(422, 'Недопустимый статус заказа.');
    }

    // Both HTTPS origins are same-site. Only the panel host receives this cookie.
    if (!session_start([
        'name' => '__Host-FMExchangeV1', 'cache_limiter' => '',
        'use_strict_mode' => 1, 'use_cookies' => 1, 'use_only_cookies' => 1, 'use_trans_sid' => 0,
        'cookie_secure' => 1, 'cookie_httponly' => 1, 'cookie_samesite' => 'Strict',
        'cookie_path' => '/', 'cookie_domain' => '', 'cookie_lifetime' => 0,
    ])) {
        reject(503, 'Сессия демонстрации недоступна.');
    }
    // Hold PHP's session lock across lookup and update, including concurrent retries.
    $orders = $_SESSION['fm_exchange_v1'] ?? [];
    if ($action !== 'list') {
        $id = $order['id'] ?? label($request->id, 128);
        $index = array_search($id, array_column($orders, 'id'), true);
        if ($action === 'create') {
            if ($index === false) {
                if (count($orders) >= 50) {
                    reject(409, 'Достигнут лимит в 50 заказов на демосессию.');
                }
                array_unshift($orders, $order);
                usort($orders, static fn($a, $b) => $b['createdAt'] <=> $a['createdAt']);
            } else {
                $order['status'] = $orders[$index]['status'];
                if ($orders[$index] !== $order) {
                    reject(409, 'Этот номер уже занят другим заказом.');
                }
            }
        } else {
            if ($index === false) {
                reject(404, 'Заказ не найден в этой сессии.');
            }
            $current = $orders[$index]['status'];
            $next = $action === 'cancel' ? 'cancelled' : $request->status;
            $step = ['new' => 'accepted', 'accepted' => 'ready'];
            if ($current !== $next && $next !== 'cancelled' && ($step[$current] ?? null) !== $next) {
                reject(409, 'Переход между этими статусами невозможен.');
            }
            $orders[$index]['status'] = $next;
        }
        $_SESSION['fm_exchange_v1'] = $orders;
    }
    if (!session_write_close()) {
        reject(503, 'Не удалось сохранить сессию.');
    }
    echo json_encode(['ok' => true, 'orders' => $orders, 'oneCEnabled' => false],
        JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR);
}

if (PHP_SAPI !== 'cli') {
    ini_set('display_errors', '0');
    try {
        handleExchange();
    } catch (Throwable) {
        reject(500, 'Ошибка демонстрационного обмена.');
    }
}
