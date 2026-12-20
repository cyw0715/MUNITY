import processorUrl from './speechProcessor.js?url&no-inline'

const models = { 'zh-CN': 'vosk-model-small-cn-0.22', 'en-US': 'vosk-model-small-en-us-0.15' }
export function supportsLocal(lang) {
  return !!(models[lang] && window.AudioWorkletNode && window.AudioContext &&
    window.WebAssembly && navigator.mediaDevices?.getUserMedia)
}

let library
function loadLibrary() {
  if (!library) library = new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = '/assets/speech/vosk-0.0.8.js?rev=2'
    script.onload = () => window.Vosk ? resolve(window.Vosk) : reject()
    script.onerror = reject
    document.head.append(script)
  }).catch(() => {
    library = null
    throw new Error('speech library unavailable')
  })
  return library
}

export function localSpeech(lang, { status, partial, result, error, end }) {
  let context, node, stream, model, decoder, timeout
  let closed = false, stopping = false, pending = 0, drained = false, finalizing = false
  const failed = '本地识别启动失败，请检查网络和浏览器存储空间，或改用手动记录'
  function releaseAudio() {
    stream?.getTracks().forEach(track => track.stop())
    stream = null
    if (node) {
      node.port.onmessage = null
      node.disconnect()
      node = null
    }
    context?.close().catch(() => {})
    context = null
  }
  function abort() {
    if (closed) return
    closed = true
    clearTimeout(timeout)
    releaseAudio()
    // The pinned library's graceful close is queued behind model loading.
    // Terminate this session's dedicated worker immediately, including its fetch.
    model?.worker.terminate()
  }
  function finish() {
    abort()
    end()
  }
  function fail(message) {
    if (closed) return
    abort()
    error(message)
  }
  function flush() {
    if (!closed && drained && pending === 0 && !finalizing) {
      finalizing = true
      decoder.retrieveFinalResult()
    }
  }
  function receive(text, complete) {
    if (closed) return
    const words = (text || '').trim().replace(/([\p{Script=Han}]) +(?=\p{Script=Han})/gu, '$1')
    if (complete) result(words)
    else partial(words)
    if (finalizing) return finish()
    pending--
    flush()
  }
  async function listen() {
    if (closed) return
    try {
      clearTimeout(timeout)
      status('请允许使用麦克风…')
      const input = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 } })
      if (closed) {
        input.getTracks().forEach(track => track.stop())
        return
      }
      stream = input
      stream.getAudioTracks()[0].onended = () => fail('麦克风已断开，请核对草稿')
      decoder = new model.KaldiRecognizer(context.sampleRate)
      decoder.on('result', e => receive(e.result.text, true))
      decoder.on('partialresult', e => receive(e.result.partial, false))
      decoder.on('error', () => fail('本地识别中断，请核对草稿后重试'))
      node = new AudioWorkletNode(context, 'speech-input', { channelCount: 1, channelCountMode: 'explicit' })
      node.onprocessorerror = () => fail('音频采集失败，请重试')
      node.port.onmessage = ({ data }) => {
        if (closed) return
        if (data === null) {
          drained = true
          releaseAudio()
          flush()
        } else {
          pending++
          decoder.acceptWaveformFloat(data, context.sampleRate)
        }
      }
      context.createMediaStreamSource(stream).connect(node)
      node.connect(context.destination)
      status('本地听写中，请开始发言…')
    } catch (e) {
      fail(e.name === 'NotAllowedError' ? '未获麦克风授权，请在浏览器设置中允许访问' : '无法使用麦克风，请检查设备或权限')
    }
  }
  async function start() {
    status('正在加载本地识别程序，准备好后再发言…')
    function heartbeat() {
      clearTimeout(timeout)
      timeout = setTimeout(() => fail('语音资源下载停滞，请检查网络后重试'), 120000)
    }
    heartbeat()
    try {
      context = new AudioContext({ sampleRate: 16000 })
      const [Vosk] = await Promise.all([loadLibrary(), context.resume(), context.audioWorklet.addModule(processorUrl)])
      if (closed) return
      const url = new URL('/assets/speech/' + models[lang] + '.tar.gz', location.origin)
      model = new Vosk.Model(url.href, -2)
      heartbeat()
      model.worker.addEventListener('error', () => fail(failed))
      model.on('progress', ({ loaded, total }) => {
        if (closed || stream) return
        heartbeat()
        const size = total ? Math.floor(loaded * 100 / total) + '%' : (loaded / 1048576).toFixed(1) + ' MB'
        status(loaded === total ? '模型已下载，正在初始化…' : '正在下载语音模型 ' + size + '，请稍候…')
      })
      model.on('error', () => fail(failed))
      model.on('load', e => e.result ? listen() : fail(failed))
    } catch { fail(failed) }
  }
  function stop() {
    if (closed || stopping) return
    stopping = true
    if (!node) return finish()
    stream.getTracks().forEach(track => track.stop())
    node.port.postMessage('flush')
  }
  return { start, stop, abort }
}
