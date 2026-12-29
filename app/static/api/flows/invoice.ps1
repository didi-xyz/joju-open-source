# Joju sandbox - Windows PowerShell 5.1 or PowerShell 7
& {
    $ErrorActionPreference = 'Stop'
    $base = 'https://joju.invalid/api/sandbox'
    $order = 'sandbox-order-1042'
    $defaults = @{TimeoutSec=30; MaximumRedirection=0; UseBasicParsing=$true; ErrorAction='Stop'}
    $session = Invoke-RestMethod @defaults -Method Post -Uri "$base/sessions" -ContentType 'application/json' -Body '{}'
    $auth = @{Authorization="Bearer $($session.token)"}

    function Invoke-JojuSample($Method, $Path, $Data, $Key) {
        $headers = $auth.Clone()
        if ($Key) { $headers['Idempotency-Key'] = $Key }
        $options = @{
            Method=$Method; Uri="$base/workspace/v1$Path"; Headers=$headers
        }
        if ($null -ne $Data) {
            $options.ContentType = 'application/json'
            $options.Body = [Text.Encoding]::UTF8.GetBytes(($Data | ConvertTo-Json -Depth 8 -Compress))
        }
        if ($Path.EndsWith('/pdf')) {
            return ,(Invoke-WebRequest @defaults @options).Content
        }
        Invoke-RestMethod @defaults @options
    }

    try {
        $customers = Invoke-JojuSample Get '/customers?search=Alpine%20AG'
        $products = Invoke-JojuSample Get '/products?search=Design'
        if ($customers.Count -ne 1 -or $products.Count -ne 1) { throw 'Expected one match' }
        $customer = $customers[0]
        $product = $products[0]
        $draft = Invoke-JojuSample Post '/invoices' @{client_id=$order; customer_id=$customer.id} "$order-draft"
        $path = "/invoices/$($draft.id)"
        $line = @{product_id=$product.id; name=$product.name; quantity='2'
                  price=$product.price; tax=$product.tax}
        $edited = Invoke-JojuSample Put $path @{version=$draft.version; items=@($line)}
        $issued = Invoke-JojuSample Post "$path/issue" @{version=$edited.version} "$order-issue"
        $pdf = Invoke-JojuSample Get "$path/pdf"
        if ([Text.Encoding]::ASCII.GetString($pdf,0,5) -ne '%PDF-') { throw 'Invalid PDF' }
        Write-Output "$($issued.number) $($pdf.Length) PDF bytes"

        $mail = Invoke-JojuSample Get "$path/delivery"
        $options = @{version=$mail.version; last_delivery_id=$mail.last_delivery_id
                     recipient=$customer.email; sender=$mail.sender; link=$false}
        $preview = Invoke-JojuSample Post "$path/delivery/preview" $options
        if (!$preview.attachments.Count -or $preview.recipient -ne $customer.email) { throw 'Check preview' }
        $sent = Invoke-JojuSample Post "$path/delivery" $options "$order-mail"
        if ($sent.status -ne 'accepted') { throw 'Check delivery history' }

        # Simulate a separate bank confirmation.
        $current = Invoke-JojuSample Get $path
        $paid = Invoke-JojuSample Post "$path/payments" @{
            version=$current.version; amount=$current.totals.balance
            currency=$current.currency; reference=$order
        } "$order-payment"
        if ($paid.payment_state -ne 'paid') { throw 'Check the outstanding balance' }
        Write-Output 'Sandbox: accepted, paid'
    } finally {
        Invoke-RestMethod @defaults -Method Delete -Uri "$base/sessions" -Headers $auth | Out-Null
    }
}
