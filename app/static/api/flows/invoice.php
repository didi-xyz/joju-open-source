<?php
// Joju sandbox · PHP 8+ with curl · php invoice.php
function request(string $method, string $path, ?array $data = null, ?string $key = null): mixed {
    global $token;
    $url = 'https://joju.invalid/api/sandbox' . ($path === '/sessions' ? '' : '/workspace/v1') . $path;
    $curl = curl_init($url);
    $headers = [];
    if (isset($token)) $headers[] = 'Authorization: Bearer ' . $token;
    if ($key) $headers[] = 'Idempotency-Key: ' . $key;
    if (isset($data)) {
        $headers[] = 'Content-Type: application/json';
        curl_setopt($curl, CURLOPT_POSTFIELDS, json_encode((object)$data, JSON_THROW_ON_ERROR));
    }
    curl_setopt_array($curl, [
        CURLOPT_TIMEOUT => 30, CURLOPT_CUSTOMREQUEST => $method, CURLOPT_FOLLOWLOCATION => false,
        CURLOPT_HTTPHEADER => $headers, CURLOPT_RETURNTRANSFER => true
    ]);
    $result = curl_exec($curl);
    $status = curl_getinfo($curl, CURLINFO_HTTP_CODE);
    if ($result === false || $status < 200 || $status >= 300) {
        throw new RuntimeException("$method $path HTTP $status");
    }
    if ($method === 'DELETE' || str_ends_with($path, '/pdf')) return $result;
    return json_decode($result, true, 64, JSON_THROW_ON_ERROR);
}

$order = 'sandbox-order-1042';
$token = request('POST', '/sessions', [])['token'];
try {
    $customers = request('GET', '/customers?search=Alpine%20AG');
    $products = request('GET', '/products?search=Design');
    if (count($customers) !== 1 || count($products) !== 1) throw new RuntimeException('Expected one match');
    $customer = $customers[0];
    $product = $products[0];
    $draft = request('POST', '/invoices', ['client_id' => $order, 'customer_id' => $customer['id']], "$order-draft");
    $path = '/invoices/' . $draft['id'];
    $line = ['product_id' => $product['id'], 'name' => $product['name'], 'quantity' => '2',
             'price' => $product['price'], 'tax' => $product['tax']];
    $edited = request('PUT', $path, ['version' => $draft['version'], 'items' => [$line]]);
    $issued = request('POST', "$path/issue", ['version' => $edited['version']], "$order-issue");
    $pdf = request('GET', "$path/pdf");
    if (!str_starts_with($pdf, '%PDF-')) throw new RuntimeException('Invalid PDF');
    echo $issued['number'], ' ', strlen($pdf), " PDF bytes\n";

    $mail = request('GET', "$path/delivery");
    $options = ['version' => $mail['version'], 'last_delivery_id' => $mail['last_delivery_id'],
                'recipient' => $customer['email'], 'sender' => $mail['sender'], 'link' => false];
    $preview = request('POST', "$path/delivery/preview", $options);
    if (!$preview['attachments'] || $preview['recipient'] !== $customer['email']) throw new RuntimeException('Check preview');
    $sent = request('POST', "$path/delivery", $options, "$order-mail");
    if ($sent['status'] !== 'accepted') throw new RuntimeException('Check delivery history');

    // Simulate a separate bank confirmation.
    $current = request('GET', $path);
    $paid = request('POST', "$path/payments", [
        'version' => $current['version'], 'amount' => $current['totals']['balance'],
        'currency' => $current['currency'], 'reference' => $order
    ], "$order-payment");
    if ($paid['payment_state'] !== 'paid') throw new RuntimeException('Check the outstanding balance');
    echo "Sandbox: accepted, paid\n";
} finally {
    request('DELETE', '/sessions');
}
