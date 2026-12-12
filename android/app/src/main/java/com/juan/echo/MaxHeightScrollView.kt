package com.juan.echo

import android.content.Context
import android.view.View
import android.widget.ScrollView

/** ScrollView que crece con su contenido hasta un alto máximo y desde ahí hace scroll. */
class MaxHeightScrollView(context: Context, private val maxHeightPx: Int) : ScrollView(context) {
    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        super.onMeasure(widthMeasureSpec, View.MeasureSpec.makeMeasureSpec(maxHeightPx, View.MeasureSpec.AT_MOST))
    }
}
