package com.juan.echo

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.view.View

/** Nueve barras redondeadas (diseño C). Las alturas se suavizan hacia el objetivo en cada frame. */
class WaveView(context: Context) : View(context) {

    private val count = 9
    private val barW = 10f
    private val gap = 6f
    private val minH = 8f
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val rect = RectF()
    private val current = FloatArray(count) { minH }
    private val target = FloatArray(count) { minH }

    var color: Int
        get() = paint.color
        set(v) { paint.color = v; invalidate() }

    /** Alturas objetivo en px (se recortan entre 8 y la altura de la vista). */
    fun setTargets(heights: FloatArray) {
        for (i in 0 until count) target[i] = heights.getOrElse(i) { minH }
        postInvalidateOnAnimation()
    }

    override fun onDraw(canvas: Canvas) {
        val maxH = height.toFloat()
        val offset = (width - (count * barW + (count - 1) * gap)) / 2f  // centradas en la franja
        var moving = false
        for (i in 0 until count) {
            val t = target[i].coerceIn(minH, maxH)
            current[i] += (t - current[i]) * 0.35f
            if (kotlin.math.abs(t - current[i]) > 0.5f) moving = true
            val x = offset + i * (barW + gap)
            val h = current[i]
            rect.set(x, (maxH - h) / 2f, x + barW, (maxH + h) / 2f)
            canvas.drawRoundRect(rect, barW / 2f, barW / 2f, paint)
        }
        if (moving) postInvalidateOnAnimation()
    }
}
