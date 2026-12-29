& {
  $ErrorActionPreference = 'Stop'
  $doc = [int](Read-Host 'Invoice ID')
  $url = "https://joju.invalid/api/workspace/v1/invoices/$doc/delivery"
  $key = Read-Host 'Joju workspace key' -AsSecureString
  $headers = @{}
  try {
    $headers.Authorization = 'Bearer ' + [Net.NetworkCredential]::new('', $key).Password
    $options = @{
      Headers = $headers
      MaximumRedirection = 0
      TimeoutSec = 60
      UseBasicParsing = $true
    }
    $draft = Invoke-RestMethod -Uri $url @options
    Write-Host 'Connected:' ($draft.senders -join ', ')
    $data = @{
      version = $draft.version
      last_delivery_id = $draft.last_delivery_id
      subject = $draft.subject
      body = $draft.body
      link = $false
    }
    foreach ($field in 'sender', 'recipient') {
      $value = (Read-Host "$field [$($draft.$field)]").Trim()
      if (!$value) { $value = $draft.$field }
      $data[$field] = $value
    }
    $post = @{
      Method = 'Post'
      ContentType = 'application/json; charset=utf-8'
      Body = [Text.Encoding]::UTF8.GetBytes(($data | ConvertTo-Json))
    }
    $preview = Invoke-RestMethod -Uri "$url/preview" @options @post
    Write-Host ($preview | ConvertTo-Json -Depth 5)

    if ($data.last_delivery_id) {
      Write-Host 'Previous delivery found. Review history before resending.'
    } elseif ((Read-Host 'Type SEND to email this PDF, or press Enter to stop') -ceq 'SEND') {
      $headers['Idempotency-Key'] = "invoice-$doc-first-email"
      Invoke-RestMethod -Uri $url @options @post
    }
  } finally {
    $headers.Clear()
    $key.Dispose()
  }
}
